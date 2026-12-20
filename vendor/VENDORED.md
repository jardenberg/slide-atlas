# Vendored: slideflow-core

- Upstream: https://github.com/michaelseliger/slideflow (MIT, see slideflow-core/LICENSE-slideflow-MIT)
- Tag v1.1.0, commit 083c3b716daa3911f4e2331376b965db57f7c5e7
- Tarball sha256 33d44d080ef1d075605690a320ef39bf322e1649278cb19901530ba525a52692
- Copied crates/slideflow-core unchanged except: tests/ and examples/ removed (not needed for the library build).
- Workspace dependency versions and Cargo.lock copied from upstream so versions resolve identically.
- The changes in the patch queue below, including the new `src/symbols.rs`, are Copyright (c) 2026 Joakim Jardenberg under the MIT License in the repository root (`LICENSE`).
- Patch queue (every change to vendor code, with reason). Source changes are marked `slide-atlas patch` where they are made (the Cargo.toml pin carries its own comment).
  1. 2026-12-20, `Cargo.toml`: crate version set to `1.1.0`, the upstream release tag, for clarity (upstream's own crate version at that tag is its workspace's `0.2.0`); it no longer inherits a workspace version. `publish = false` is added so the patched copy can never be published under upstream's crate name.
  2. 2026-12-20, `src/render/text.rs` `font_family()`: the authored font family is CSS-quoted. Unquoted names with a token that starts with a digit ("Example Sans 3.1", "Univers 57 Condensed") are invalid CSS identifiers, so usvg dropped the whole family list and rendered in Times.
  3. 2026-12-20, `src/render/image.rs`: TIFF images declared as `image/tif` or `image/x-tiff` are decoded like `image/tiff` instead of becoming placeholders.
  4. 2026-12-20, `src/pptx/parser.rs` `extract_texts()`: text of footer, date, slide-number and header placeholders goes to a new `SlideContent.footers` list instead of `texts`, so it no longer becomes a slide's title, body or "same words" fingerprint. Slide content hashes (`hash.rs`) are unaffected. The same function reads the speaker-notes page, so the notes page's own date, number and header text (for example a printed date) is no longer part of the stored notes either; it is dropped, not kept, because it is page furniture.
  5. 2026-12-20, new `src/symbols.rs` (declared in `src/lib.rs`): translates Wingdings private-use codes (U+F020–U+F0FF, how PowerPoint stores characters typed with `<a:sym typeface="Wingdings">`) to Unicode, e.g. U+F0E0 to →. Wingdings is assumed whatever font the run names: in the archive this was built on, most runs with such characters name Wingdings, and a few name Calibri with Wingdings codes. Codes whose picture is a digit or letter are left alone, so word fingerprints never change. `pptx/parser.rs` applies it to extracted text.
  6. 2026-12-20, `src/render/text.rs` `emit_line()`: previews draw text through `symbols::for_preview`: Wingdings codes translated (unless the run itself names a symbol font) and invisible variation selectors and zero-width joiners left out, since a fallback font can draw them as boxes.
