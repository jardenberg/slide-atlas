//! atlas-pptx — the Slide Atlas extractor.
//!
//! Reads .pptx bytes (never the original file in place: callers pass copies from
//! the content-addressed store), and emits one JSON document per deck following
//! the `slide-atlas/extract@1` contract, plus JPEG renders per slide.
//!
//! Everything in the JSON is either OBSERVED (read verbatim from the package) or
//! DERIVED (computed deterministically from observed bytes, e.g. hashes). The
//! extractor never infers. The layer above labels facts accordingly.

use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Instant;

use clap::{Parser, Subcommand};
use rayon::prelude::*;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

use slideflow_core::hash::slide_content_hash;
use slideflow_core::opc::{rel_type, resolve_target, Package, Relationship};
use slideflow_core::pptx::PresentationFile;
use slideflow_core::render::{render_slide, RenderOptions, RENDER_VERSION};

const CONTRACT: &str = "slide-atlas/extract@1";
const EXTRACTOR_VERSION: &str = env!("CARGO_PKG_VERSION");
const SLIDEFLOW: &str = "slideflow-core v1.1.0 (083c3b7)";

#[derive(Parser)]
#[command(name = "atlas-pptx", version, about = "Slide Atlas PPTX extractor")]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// Extract one deck and print its JSON to stdout.
    One {
        path: PathBuf,
        #[arg(long)]
        render_dir: Option<PathBuf>,
        #[arg(long, default_value_t = 1600)]
        width: u32,
        #[arg(long, default_value_t = 400)]
        thumb: u32,
        #[arg(long)]
        font_dir: Vec<PathBuf>,
    },
    /// Extract many decks. Manifest: JSON lines {"sha256": "...", "path": "..."}.
    Batch {
        manifest: PathBuf,
        #[arg(long)]
        out: PathBuf,
        #[arg(long, default_value_t = 1600)]
        width: u32,
        #[arg(long, default_value_t = 400)]
        thumb: u32,
        #[arg(long)]
        font_dir: Vec<PathBuf>,
        #[arg(long)]
        no_render: bool,
        #[arg(long)]
        force: bool,
        #[arg(long)]
        threads: Option<usize>,
    },
}

fn main() {
    let cli = Cli::parse();
    match cli.cmd {
        Cmd::One { path, render_dir, width, thumb, font_dir } => {
            let fonts = build_fonts(&font_dir);
            let bytes = fs::read(&path).unwrap_or_else(|e| {
                eprintln!("read {}: {e}", path.display());
                std::process::exit(2)
            });
            let sha = sha256_hex(&bytes);
            let rd = render_dir.map(|d| d.join(&sha));
            let v = extract_deck(&bytes, &sha, rd.as_deref(), "", width, thumb, &fonts);
            println!("{}", serde_json::to_string_pretty(&v).unwrap());
        }
        Cmd::Batch { manifest, out, width, thumb, font_dir, no_render, force, threads } => {
            if let Some(t) = threads {
                rayon::ThreadPoolBuilder::new().num_threads(t).build_global().ok();
            }
            run_batch(&manifest, &out, width, thumb, &font_dir, no_render, force);
        }
    }
}

fn run_batch(
    manifest: &Path,
    out: &Path,
    width: u32,
    thumb: u32,
    font_dir: &[PathBuf],
    no_render: bool,
    force: bool,
) {
    let f = fs::File::open(manifest).expect("open manifest");
    let mut items: Vec<(String, PathBuf)> = Vec::new();
    for line in BufReader::new(f).lines().map_while(Result::ok) {
        if line.trim().is_empty() {
            continue;
        }
        let v: Value = serde_json::from_str(&line).expect("manifest line is JSON");
        items.push((
            v["sha256"].as_str().expect("sha256").to_string(),
            PathBuf::from(v["path"].as_str().expect("path")),
        ));
    }
    let ext_dir = out.join("extract");
    let ren_dir = out.join("renders");
    fs::create_dir_all(&ext_dir).unwrap();
    fs::create_dir_all(&ren_dir).unwrap();
    let fonts = build_fonts(font_dir);
    let total = items.len();
    let done = AtomicUsize::new(0);
    let failed = AtomicUsize::new(0);
    let skipped = AtomicUsize::new(0);
    let t0 = Instant::now();

    items.par_iter().for_each(|(sha, path)| {
        let json_path = ext_dir.join(format!("{sha}.json"));
        if !force && json_path.exists() {
            if let Ok(s) = fs::read_to_string(&json_path) {
                if let Ok(v) = serde_json::from_str::<Value>(&s) {
                    if v["extractor"]["version"] == EXTRACTOR_VERSION && v["error"].is_null() {
                        skipped.fetch_add(1, Ordering::Relaxed);
                        done.fetch_add(1, Ordering::Relaxed);
                        return;
                    }
                }
            }
        }
        let result = catch_unwind(AssertUnwindSafe(|| {
            let bytes = fs::read(path).map_err(|e| format!("read: {e}"))?;
            let actual = sha256_hex(&bytes);
            if &actual != sha {
                return Err(format!("sha mismatch: manifest {sha}, file {actual}"));
            }
            let rd = if no_render { None } else { Some(ren_dir.join(sha)) };
            let rel_prefix = format!("renders/{sha}/");
            Ok(extract_deck(&bytes, sha, rd.as_deref(), &rel_prefix, width, thumb, &fonts))
        }));
        let v = match result {
            Ok(Ok(v)) => v,
            Ok(Err(e)) => error_doc(sha, &e),
            Err(p) => {
                let msg = p
                    .downcast_ref::<String>()
                    .cloned()
                    .or_else(|| p.downcast_ref::<&str>().map(|s| s.to_string()))
                    .unwrap_or_else(|| "panic".into());
                error_doc(sha, &format!("panic: {msg}"))
            }
        };
        if !v["error"].is_null() {
            failed.fetch_add(1, Ordering::Relaxed);
        }
        let tmp = json_path.with_extension("json.tmp");
        fs::write(&tmp, serde_json::to_vec(&v).unwrap()).unwrap();
        fs::rename(&tmp, &json_path).unwrap();
        let n = done.fetch_add(1, Ordering::Relaxed) + 1;
        if n % 10 == 0 || n == total {
            eprintln!(
                "[{n}/{total}] {:.0}s elapsed, failed {}",
                t0.elapsed().as_secs_f64(),
                failed.load(Ordering::Relaxed)
            );
        }
    });
    let summary = json!({
        "total": total,
        "skipped_unchanged": skipped.load(Ordering::Relaxed),
        "failed": failed.load(Ordering::Relaxed),
        "seconds": t0.elapsed().as_secs_f64(),
        "extractor": EXTRACTOR_VERSION,
    });
    println!("{summary}");
}

fn error_doc(sha: &str, err: &str) -> Value {
    json!({
        "contract": CONTRACT,
        "extractor": extractor_info(),
        "file_sha256": sha,
        "error": err,
        "deck": null,
        "slides": [],
    })
}

fn extractor_info() -> Value {
    json!({
        "name": "atlas-pptx",
        "version": EXTRACTOR_VERSION,
        "engine": SLIDEFLOW,
        "render_version": RENDER_VERSION,
    })
}

// ---------------------------------------------------------------------------
// Fonts and rendering
// ---------------------------------------------------------------------------

fn build_fonts(dirs: &[PathBuf]) -> Arc<fontdb::Database> {
    let mut db = fontdb::Database::new();
    db.load_system_fonts();
    for d in dirs {
        db.load_fonts_dir(d);
    }
    slideflow_core::fonts::register_bundled_fonts(&mut db);
    slideflow_core::export::set_generic_families(&mut db);
    // macOS LastResort.otf claims every code point and draws placeholder
    // boxes. When usvg picks it as the fallback for one emoji or symbol it
    // reshapes the whole text chunk with it, so a full line turns into boxes.
    let last_resort: Vec<fontdb::ID> = db
        .faces()
        .filter(|f| match &f.source {
            fontdb::Source::File(p) => p.file_name().is_some_and(|n| n.to_string_lossy().starts_with("LastResort")),
            _ => false,
        })
        .map(|f| f.id)
        .collect();
    for id in last_resort {
        db.remove_face(id);
    }
    Arc::new(db)
}

fn deck_fonts(base: &Arc<fontdb::Database>, pf: &PresentationFile) -> Arc<fontdb::Database> {
    let fonts = &pf.embedded_font_set().fonts;
    if fonts.is_empty() {
        return base.clone();
    }
    let mut db = (**base).clone();
    for f in fonts {
        db.load_font_data(f.bytes.clone());
    }
    Arc::new(db)
}

/// Fallback font for a character the line's own font lacks.
///
/// usvg shapes the whole line again with the fallback font and, when that
/// font has every character on the line, draws the whole line with it. Its
/// default choice is the first font that has the character, so a symbol font
/// (whose letter slots hold pictures) or a script font could take over a line.
/// Preference here, in order:
/// 1. a font that has the character but no Latin letters, so only that glyph
///    is borrowed and the line keeps its own font (emoji fonts last, except
///    for emoji);
/// 2. a plain sans font, closest in weight and slant;
/// 3. any other font, closest in weight and slant.
///
/// Symbol fonts are never used as a fallback. Coverage answers are cached per
/// slide; font ids are only stable within one font database.
fn fallback_selector() -> usvg::FallbackSelectionFn<'static> {
    let covers: Mutex<HashMap<(fontdb::ID, char), bool>> = Mutex::new(HashMap::new());
    Box::new(move |c, used, db| {
        let db: &fontdb::Database = db;
        let has = |id: fontdb::ID, ch: char| -> bool {
            if let Some(v) = covers.lock().ok().and_then(|m| m.get(&(id, ch)).copied()) {
                return v;
            }
            let v = db
                .with_face_data(id, |data, index| {
                    ttf_parser::Face::parse(data, index).ok().and_then(|f| f.glyph_index(ch)).is_some()
                })
                .unwrap_or(false);
            if let Ok(mut m) = covers.lock() {
                m.insert((id, ch), v);
            }
            v
        };
        let family = |f: &fontdb::FaceInfo| {
            f.families
                .iter()
                .find(|x| x.1 == fontdb::Language::English_UnitedStates)
                .or_else(|| f.families.first())
                .map(|x| x.0.clone())
                .unwrap_or_default()
        };
        let base = used.first().and_then(|id| db.face(*id));
        let style_cost = |f: &fontdb::FaceInfo| -> u32 {
            base.map_or(0, |b| {
                u32::from(f.style != b.style) * 1000 + u32::from(f.weight.0.abs_diff(b.weight.0))
            })
        };
        let candidates: Vec<&fontdb::FaceInfo> = db
            .faces()
            .filter(|f| !used.contains(&f.id) && !slideflow_core::symbols::is_symbol_font(&family(f)) && has(f.id, c))
            .collect();
        let emoji_char = (c as u32) >= 0x1F000;
        let is_emoji_font = |f: &fontdb::FaceInfo| family(f).to_ascii_lowercase().contains("emoji");
        let no_latin = candidates
            .iter()
            .filter(|f| !(has(f.id, 'a') && has(f.id, 'e') && has(f.id, 'n')))
            .min_by_key(|f| (is_emoji_font(f) != emoji_char, style_cost(f)));
        if let Some(f) = no_latin {
            return Some(f.id);
        }
        const PLAIN: &[&str] = &["Helvetica Neue", "Helvetica", "Arial", "Arial Unicode MS", "Lucida Grande", "Geneva"];
        let plain = candidates
            .iter()
            .filter_map(|f| PLAIN.iter().position(|p| family(f).eq_ignore_ascii_case(p)).map(|i| (i, *f)))
            .min_by_key(|(i, f)| (style_cost(f), *i));
        if let Some((_, f)) = plain {
            return Some(f.id);
        }
        candidates.iter().min_by_key(|f| style_cost(f)).map(|f| f.id)
    })
}

fn rasterize(svg: &str, db: &Arc<fontdb::Database>, width: u32) -> Result<tiny_skia::Pixmap, String> {
    let opt = usvg::Options {
        fontdb: db.clone(),
        font_resolver: usvg::FontResolver {
            select_font: usvg::FontResolver::default_font_selector(),
            select_fallback: fallback_selector(),
        },
        ..Default::default()
    };
    let tree = usvg::Tree::from_str(svg, &opt).map_err(|e| format!("svg parse: {e}"))?;
    let size = tree.size();
    if !(size.width() > 0.0 && size.height() > 0.0) {
        return Err("zero-sized slide".into());
    }
    let scale = width as f32 / size.width();
    let h = ((size.height() * scale).round() as u32).max(1);
    let mut pm = tiny_skia::Pixmap::new(width, h).ok_or("pixmap alloc failed")?;
    pm.fill(tiny_skia::Color::WHITE);
    resvg::render(&tree, tiny_skia::Transform::from_scale(scale, scale), &mut pm.as_mut());
    Ok(pm)
}

fn to_rgb(pm: &tiny_skia::Pixmap) -> image::RgbImage {
    let mut rgb = Vec::with_capacity((pm.width() * pm.height() * 3) as usize);
    for px in pm.data().chunks_exact(4) {
        rgb.extend_from_slice(&px[..3]);
    }
    image::RgbImage::from_raw(pm.width(), pm.height(), rgb).expect("rgb buffer")
}

fn save_jpeg(img: &image::RgbImage, path: &Path, q: u8) -> Result<(), String> {
    let f = fs::File::create(path).map_err(|e| e.to_string())?;
    let mut w = std::io::BufWriter::new(f);
    let mut enc = image::codecs::jpeg::JpegEncoder::new_with_quality(&mut w, q);
    enc.encode_image(img).map_err(|e| e.to_string())?;
    w.flush().map_err(|e| e.to_string())
}

/// 64-bit difference hash of the rendered slide (DERIVED). Near-identical
/// renders differ in few bits.
fn dhash(img: &image::RgbImage) -> String {
    let gray = image::imageops::grayscale(img);
    let small = image::imageops::resize(&gray, 9, 8, image::imageops::FilterType::Triangle);
    let mut bits: u64 = 0;
    for y in 0..8 {
        for x in 0..8 {
            let l = small.get_pixel(x, y)[0];
            let r = small.get_pixel(x + 1, y)[0];
            bits = (bits << 1) | u64::from(l > r);
        }
    }
    format!("{bits:016x}")
}

/// Standard deviation of the grey levels of a small copy of the render.
/// Near zero means the preview is a flat colour.
fn contrast(img: &image::RgbImage) -> f64 {
    let gray = image::imageops::grayscale(img);
    let small = image::imageops::resize(&gray, 64, 36, image::imageops::FilterType::Triangle);
    let px: Vec<f64> = small.pixels().map(|p| f64::from(p[0])).collect();
    let n = px.len() as f64;
    let mean = px.iter().sum::<f64>() / n;
    (px.iter().map(|v| (v - mean) * (v - mean)).sum::<f64>() / n).sqrt()
}

fn render_one(
    pf: &PresentationFile,
    idx: usize,
    has_text: bool,
    unmapped_symbols: bool,
    db: &Arc<fontdb::Database>,
    dir: Option<&Path>,
    rel_prefix: &str,
    width: u32,
    thumb: u32,
) -> Value {
    let opts = RenderOptions { max_image_px: Some(width.saturating_mul(2)), ..Default::default() };
    let outcome = match render_slide(pf, idx, &opts) {
        Ok(o) => o,
        Err(e) => return json!({"error": format!("render: {e}")}),
    };
    let mut v = json!({
        "dropped": outcome.dropped,
        "approximate": !outcome.dropped.is_empty(),
    });
    let mut dropped = outcome.dropped.clone();
    if unmapped_symbols {
        dropped.push("symbol characters the preview cannot translate".to_string());
        v["dropped"] = json!(dropped);
        v["approximate"] = json!(true);
    }
    let Some(dir) = dir else { return v };
    match rasterize(&outcome.svg, db, width) {
        Ok(pm) => {
            let img = to_rgb(&pm);
            let full = dir.join(format!("{idx}.jpg"));
            let th_h = ((img.height() as f32) * (thumb as f32) / (img.width() as f32)).round().max(1.0) as u32;
            let small = image::imageops::resize(&img, thumb, th_h, image::imageops::FilterType::Triangle);
            let th = dir.join(format!("{idx}_t.jpg"));
            let r1 = save_jpeg(&img, &full, 85);
            let r2 = save_jpeg(&small, &th, 80);
            v["dhash"] = json!(dhash(&img));
            let c = contrast(&img);
            v["contrast"] = json!((c * 100.0).round() / 100.0);
            // Below 3 the picture fingerprint is unreliable ("looks similar"
            // leaves these out). Below 2 a slide with text almost certainly
            // shows none of it: one short line on a plain background measures
            // 2.6-3.0, slides whose text did not render 1.6.
            v["uniform"] = json!(c < 3.0);
            if c < 2.0 && has_text {
                dropped.push("blank-looking preview of a slide that has text".to_string());
                v["dropped"] = json!(dropped);
                v["approximate"] = json!(true);
            }
            v["width"] = json!(img.width());
            v["height"] = json!(img.height());
            if let (Ok(()), Ok(())) = (&r1, &r2) {
                v["full"] = json!(format!("{rel_prefix}{idx}.jpg"));
                v["thumb"] = json!(format!("{rel_prefix}{idx}_t.jpg"));
            } else {
                v["error"] = json!(format!("write: {:?} {:?}", r1.err(), r2.err()));
            }
        }
        Err(e) => v["error"] = json!(e),
    }
    v
}

// ---------------------------------------------------------------------------
// Extraction
// ---------------------------------------------------------------------------

fn sha256_hex(bytes: &[u8]) -> String {
    let mut h = Sha256::new();
    h.update(bytes);
    h.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

fn parse_xml(bytes: &[u8]) -> Option<roxmltree::Document<'_>> {
    let s = std::str::from_utf8(bytes).ok()?;
    let s = s.trim_start_matches('\u{feff}');
    let opts = roxmltree::ParsingOptions { allow_dtd: true, ..Default::default() };
    roxmltree::Document::parse_with_options(s, opts).ok()
}

/// Leaf children of the root element as name → text (docProps core/app).
fn leaf_props(pkg: &Package, part: Option<String>) -> Map<String, Value> {
    let mut m = Map::new();
    let Some(part) = part else { return m };
    let Some(bytes) = pkg.part(&part) else { return m };
    let Some(doc) = parse_xml(bytes) else { return m };
    for n in doc.root_element().children().filter(|n| n.is_element()) {
        if n.children().any(|c| c.is_element()) {
            continue;
        }
        let t = n.text().unwrap_or("").trim();
        if !t.is_empty() {
            m.insert(n.tag_name().name().to_string(), json!(t));
        }
    }
    m
}

fn root_rel(pkg: &Package, rt: &str) -> Option<String> {
    pkg.rels_for("")
        .ok()?
        .into_iter()
        .find(|r| r.rel_type == rt && !r.external)
        .map(|r| resolve_target("", &r.target))
}

fn texts_of(doc: &roxmltree::Document, local: &str) -> Vec<String> {
    doc.descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == local)
        .filter_map(|n| n.text().map(|t| t.trim().to_string()))
        .filter(|t| !t.is_empty())
        .collect()
}

fn joined_text(node: roxmltree::Node) -> String {
    node.descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == "t")
        .filter_map(|n| n.text())
        .collect::<Vec<_>>()
        .join("")
        .trim()
        .to_string()
}

fn pt_values(node: roxmltree::Node) -> Vec<String> {
    node.descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == "pt")
        .filter_map(|pt| {
            pt.children()
                .find(|c| c.is_element() && c.tag_name().name() == "v")
                .and_then(|v| v.text())
                .map(|s| s.to_string())
        })
        .collect()
}

fn child<'a, 'i>(node: roxmltree::Node<'a, 'i>, local: &str) -> Option<roxmltree::Node<'a, 'i>> {
    node.children().find(|c| c.is_element() && c.tag_name().name() == local)
}

fn parse_chart(bytes: &[u8], part: &str) -> Value {
    let Some(doc) = parse_xml(bytes) else {
        return json!({"part": part, "error": "unparseable"});
    };
    let mut title = None;
    let mut types = Vec::new();
    let mut series = Vec::new();
    let mut axis_titles = Vec::new();
    for n in doc.descendants().filter(|n| n.is_element()) {
        let name = n.tag_name().name();
        if name == "title" {
            let t = joined_text(n);
            let parent = n.parent_element().map(|p| p.tag_name().name()).unwrap_or("");
            if parent == "chart" && title.is_none() && !t.is_empty() {
                title = Some(t);
            } else if parent.ends_with("Ax") && !t.is_empty() {
                axis_titles.push(t);
            }
        } else if name.ends_with("Chart")
            && n.parent_element().map(|p| p.tag_name().name()) == Some("plotArea")
        {
            types.push(name.to_string());
        } else if name == "ser" {
            let sname = child(n, "tx")
                .map(|tx| {
                    tx.descendants()
                        .filter(|d| d.is_element() && d.tag_name().name() == "v")
                        .filter_map(|d| d.text())
                        .collect::<Vec<_>>()
                        .join(" ")
                })
                .filter(|s| !s.is_empty())
                .or_else(|| child(n, "tx").map(joined_text).filter(|s| !s.is_empty()));
            let cats = child(n, "cat").or_else(|| child(n, "xVal")).map(pt_values).unwrap_or_default();
            let vals = child(n, "val").or_else(|| child(n, "yVal")).map(pt_values).unwrap_or_default();
            series.push(json!({"name": sname, "categories": cats, "values": vals}));
        }
    }
    json!({"part": part, "title": title, "types": types, "axis_titles": axis_titles, "series": series})
}

fn rel_kind(r: &Relationship) -> &'static str {
    let t = r.rel_type.as_str();
    if t == rel_type::IMAGE {
        "image"
    } else if t.ends_with("/chart") {
        "chart"
    } else if t.ends_with("/chartEx") {
        "chartex"
    } else if t.ends_with("/diagramData") {
        "smartart"
    } else if t.ends_with("/video") {
        "video"
    } else if t.ends_with("/audio") {
        "audio"
    } else if t.ends_with("/media") {
        "media"
    } else if t.ends_with("/oleObject") || t.ends_with("/package") {
        "ole"
    } else if t.ends_with("/hyperlink") {
        "hyperlink"
    } else {
        "other"
    }
}

fn norm_text_hash(texts: &[String]) -> Option<String> {
    let joined = texts.join(" ").to_lowercase();
    let cleaned: String = joined
        .chars()
        .map(|c| if c.is_alphanumeric() { c } else { ' ' })
        .collect();
    let norm = cleaned.split_whitespace().collect::<Vec<_>>().join(" ");
    if norm.is_empty() {
        None
    } else {
        Some(format!("nt1:{}", sha256_hex(norm.as_bytes())))
    }
}

fn root_attr(bytes: &[u8], attr: &str) -> Option<String> {
    let doc = parse_xml(bytes)?;
    doc.root_element().attribute(attr).map(|s| s.to_string())
}

fn layout_info(pf: &PresentationFile, slide_part: &str) -> Value {
    let pkg = &pf.package;
    let layout = pf.layout_of_slide(slide_part).ok().flatten();
    let mut v = json!({"layout_part": layout});
    if let Some(l) = &layout {
        if let Some(doc) = pkg.part(l).and_then(parse_xml) {
            let root = doc.root_element();
            v["layout_type"] = json!(root.attribute("type"));
            v["layout_name"] = json!(child(root, "cSld").and_then(|c| c.attribute("name")));
        }
        let master = pf.master_of_layout(l).ok().flatten();
        v["master_part"] = json!(master);
        if let Some(m) = &master {
            let theme = pf.theme_of_master(m).ok().flatten();
            v["theme_part"] = json!(theme);
            if let Some(t) = &theme {
                v["theme_name"] = json!(pkg.part(t).and_then(|b| root_attr(b, "name")));
            }
        }
    }
    v
}

fn extract_slide(
    pf: &PresentationFile,
    idx: usize,
    db: &Arc<fontdb::Database>,
    render_dir: Option<&Path>,
    rel_prefix: &str,
    width: u32,
    thumb: u32,
) -> Value {
    let pkg = &pf.package;
    let part = match pf.slide_part(idx) {
        Ok(p) => p.to_string(),
        Err(e) => return json!({"index": idx, "error": e.to_string()}),
    };
    let mut v = json!({"index": idx, "part": part});
    match pf.slide_content(idx) {
        Ok(c) => {
            v["title"] = json!(c.title);
            v["norm_text_hash"] = json!(norm_text_hash(&c.texts));
            v["texts"] = json!(c.texts);
            v["footers"] = json!(c.footers);
            v["notes"] = json!(c.notes);
        }
        Err(e) => v["text_error"] = json!(e.to_string()),
    }
    v["content_hash"] = json!(slide_content_hash(pkg, &part).ok());
    let xml = pkg.part(&part).unwrap_or_default();
    if let Some(doc) = parse_xml(xml) {
        v["hidden"] = json!(doc.root_element().attribute("show") == Some("0"));
        let mut alts = Vec::new();
        for n in doc.descendants().filter(|n| n.is_element() && n.tag_name().name() == "cNvPr") {
            for a in ["descr", "title"] {
                if let Some(t) = n.attribute(a).map(str::trim).filter(|t| !t.is_empty()) {
                    alts.push(t.to_string());
                }
            }
        }
        v["alt_texts"] = json!(alts);
    }
    v["layout"] = layout_info(pf, &part);

    let rels = pkg.rels_for(&part).unwrap_or_default();
    let mut charts = Vec::new();
    let mut smartart = Vec::new();
    let mut media = Vec::new();
    let mut links = Vec::new();
    let mut seen = std::collections::BTreeSet::new();
    for r in &rels {
        let kind = rel_kind(r);
        if r.external {
            if kind == "hyperlink" || kind == "image" || kind == "video" || kind == "media" {
                links.push(json!({"kind": kind, "target": r.target}));
            }
            continue;
        }
        let target = resolve_target(&part, &r.target);
        // A video or audio file is linked twice (a "video" and a "media"
        // relationship to the same part): count each part once.
        let key_kind = if matches!(kind, "video" | "audio" | "media") { "av" } else { kind };
        if !seen.insert((key_kind, target.clone())) {
            continue;
        }
        match kind {
            "chart" => {
                if let Some(b) = pkg.part(&target) {
                    charts.push(parse_chart(b, &target));
                }
            }
            "chartex" => {
                if let Some(doc) = pkg.part(&target).and_then(parse_xml) {
                    let mut t = texts_of(&doc, "t");
                    t.extend(texts_of(&doc, "v"));
                    charts.push(json!({"part": target, "chartex": true, "texts": t}));
                }
            }
            "smartart" => {
                if let Some(doc) = pkg.part(&target).and_then(parse_xml) {
                    smartart.push(json!({"part": target, "texts": texts_of(&doc, "t")}));
                }
            }
            "image" | "video" | "audio" | "media" | "ole" => {
                if let Some(b) = pkg.part(&target) {
                    media.push(json!({"kind": kind, "part": target, "bytes": b.len(), "sha256": sha256_hex(b)}));
                }
            }
            _ => {}
        }
    }
    v["charts"] = json!(charts);
    v["smartart"] = json!(smartart);
    v["media"] = json!(media);
    v["links"] = json!(links);
    let has_text = v["texts"].as_array().is_some_and(|t| !t.is_empty());
    // Private-use characters left after the Wingdings translation have no
    // meaning outside their symbol font, so the preview may not show them.
    let pua = |key: &str| {
        v[key].as_array().is_some_and(|t| {
            t.iter().filter_map(Value::as_str).any(|s| s.chars().any(|c| ('\u{E000}'..='\u{F8FF}').contains(&c)))
        })
    };
    let unmapped_symbols = pua("texts") || pua("footers");
    v["render"] = render_one(pf, idx, has_text, unmapped_symbols, db, render_dir, rel_prefix, width, thumb);
    v
}

fn extract_deck(
    bytes: &[u8],
    sha: &str,
    render_dir: Option<&Path>,
    rel_prefix: &str,
    width: u32,
    thumb: u32,
    fonts: &Arc<fontdb::Database>,
) -> Value {
    let pf = match PresentationFile::from_bytes(bytes) {
        Ok(pf) => pf,
        Err(e) => return error_doc(sha, &format!("open: {e}")),
    };
    if let Some(d) = render_dir {
        if let Err(e) = fs::create_dir_all(d) {
            return error_doc(sha, &format!("render dir: {e}"));
        }
    }
    let pkg = &pf.package;
    let core = leaf_props(pkg, root_rel(pkg, rel_type::CORE_PROPS));
    let app = leaf_props(pkg, root_rel(pkg, rel_type::EXTENDED_PROPS));
    let efs = pf.embedded_font_set();
    let embedded: Vec<&str> = efs.fonts.iter().map(|f| f.family.as_str()).collect();
    let skipped: Vec<Value> = efs.skipped.iter().map(|f| json!({"family": f.family, "note": f.note})).collect();
    let db = deck_fonts(fonts, &pf);
    let n = pf.slide_count();
    let slides: Vec<Value> = (1..=n)
        .into_par_iter()
        .map(|i| extract_slide(&pf, i, &db, render_dir, rel_prefix, width, thumb))
        .collect();
    json!({
        "contract": CONTRACT,
        "extractor": extractor_info(),
        "file_sha256": sha,
        "error": null,
        "deck": {
            "bytes": bytes.len(),
            "slide_count": n,
            "slide_width_emu": pf.slide_width_emu,
            "slide_height_emu": pf.slide_height_emu,
            "core": core,
            "app": app,
            "embedded_fonts": embedded,
            "embedded_fonts_skipped": skipped,
            "has_macros": pkg.part_names().any(|p| p.ends_with("vbaProject.bin")),
            "part_count": pkg.part_names().count(),
        },
        "slides": slides,
    })
}
