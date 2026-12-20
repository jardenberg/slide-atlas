//! slide-atlas patch: translate symbol-font private-use codes to Unicode.
//!
//! When a character is typed in a symbol font (`<a:sym typeface="Wingdings">`),
//! PowerPoint stores the font's byte code moved into the Private Use Area,
//! U+F020–U+F0FF. Those code points mean nothing outside that font. The
//! renderer does not read `a:sym`, so it falls back to whatever font claims
//! the code point, often another symbol font whose letter slots hold pictures,
//! and the whole line turns into pictures. The text shown and searched also
//! carries the meaningless code.
//!
//! [`map_private_use`] replaces those codes with the Unicode characters
//! Wingdings draws, choosing widely available code points. Wingdings is
//! assumed: it is the only symbol font used with private-use characters in the
//! archive Slide Atlas was built on (checked 20 December 2026). Codes whose Wingdings
//! picture is a digit or letter (the circled numbers) are left unmapped, so
//! word fingerprints, which ignore symbols, never change.

use std::borrow::Cow;

const PUA_FIRST: char = '\u{F020}';
const PUA_LAST: char = '\u{F0FF}';

/// The Unicode character for a Wingdings byte code, if there is a good one.
pub fn wingdings_char(code: u8) -> Option<char> {
    let c = match code {
        0x20 => ' ',
        0x21 => '✎',
        0x22 => '✂',
        0x23 => '✁',
        0x24 => '👓',
        0x25 => '🔔',
        0x26 => '📖',
        0x27 => '🕯',
        0x28 => '☎',
        0x29 => '✆',
        0x2A | 0x2B => '✉',
        0x2C => '📪',
        0x2D => '📫',
        0x2E => '📬',
        0x2F => '📭',
        0x30 => '📁',
        0x31 => '📂',
        0x32..=0x34 => '📄',
        0x35 => '🗄',
        0x36 => '⌛',
        0x37 => '⌨',
        0x38 => '🖱',
        0x39 => '🖲',
        0x3A => '💻',
        0x3B => '💽',
        0x3C | 0x3D => '💾',
        0x3E => '✇',
        0x3F | 0x40 => '✍',
        0x41 => '✌',
        0x42 => '👌',
        0x43 => '👍',
        0x44 => '👎',
        0x45 => '☜',
        0x46 => '☞',
        0x47 => '☝',
        0x48 => '☟',
        0x49 => '🖐',
        0x4A => '☺',
        0x4B => '😐',
        0x4C => '☹',
        0x4D => '💣',
        0x4E => '☠',
        0x4F => '🏳',
        0x50 => '🚩',
        0x51 => '✈',
        0x52 => '☼',
        0x53 => '💧',
        0x54 => '❄',
        0x55 => '✝',
        0x56 => '✞',
        0x57 => '✟',
        0x58 => '✠',
        0x59 => '✡',
        0x5A => '☪',
        0x5B => '☯',
        0x5C => '🕉',
        0x5D => '☸',
        0x5E..=0x69 => char::from_u32(0x2648 + u32::from(code - 0x5E))?,
        0x6A | 0x6B => '&',
        0x6C => '●',
        0x6D => '❍',
        0x6E => '■',
        0x6F => '□',
        0x70 => '◻',
        0x71 => '❑',
        0x72 => '❒',
        0x73 => '⬧',
        0x74 => '⧫',
        0x75 => '◆',
        0x76 => '❖',
        0x77 => '⬥',
        0x78 => '⌧',
        0x79 => '⍓',
        0x7A => '⌘',
        0x7B | 0x7C => '🏵',
        0x7D => '“',
        0x7E => '”',
        0x96..=0x9D => '❧',
        0x9E => '·',
        0x9F => '•',
        0xA0 => '▪',
        0xA1 => '○',
        0xA2 => '◯',
        0xA3 | 0xA4 => '◉',
        0xA5 => '◎',
        0xA6 => '❍',
        0xA7 => '▪',
        0xA8 => '◻',
        0xA9 | 0xAA => '✦',
        0xAB => '★',
        0xAC => '✶',
        0xAD => '✴',
        0xAE => '✹',
        0xAF => '✵',
        0xB0 | 0xB1 => '⌖',
        0xB2 => '⟡',
        0xB3 => '⌑',
        0xB4 => '?',
        0xB5 => '✪',
        0xB6 => '✰',
        0xB7..=0xC2 => char::from_u32(0x1F550 + u32::from(code - 0xB7))?,
        0xC3 | 0xC7 => '↰',
        0xC4 | 0xC8 => '↱',
        0xC5 | 0xC9 => '↲',
        0xC6 | 0xCA => '↳',
        0xCB..=0xD4 => '❦',
        0xD5 => '⌫',
        0xD6 => '⌦',
        0xD7 => '◄',
        0xD8 => '➢',
        0xD9 | 0xDD => '▲',
        0xDA | 0xDE => '▼',
        0xDB => '◀',
        0xDC => '▶',
        0xDF => '←',
        0xE0 => '→',
        0xE1 => '↑',
        0xE2 => '↓',
        0xE3 => '↖',
        0xE4 => '↗',
        0xE5 => '↙',
        0xE6 => '↘',
        0xE7 => '⬅',
        0xE8 => '➔',
        0xE9 => '⬆',
        0xEA => '⬇',
        0xEB => '⬉',
        0xEC => '⬈',
        0xED => '⬋',
        0xEE => '⬊',
        0xEF => '⇦',
        0xF0 => '⇨',
        0xF1 => '⇧',
        0xF2 => '⇩',
        0xF3 => '⬄',
        0xF4 => '⇳',
        0xF5 => '⬀',
        0xF6 => '⬁',
        0xF7 => '⬃',
        0xF8 => '⬂',
        0xF9 => '▭',
        0xFA => '▫',
        0xFB => '✗',
        0xFC => '✓',
        0xFD => '☒',
        0xFE => '☑',
        0xFF => '⊞',
        _ => return None,
    };
    Some(c)
}

/// Replace symbol-font private-use codes (U+F020–U+F0FF) with Unicode.
/// Text without such codes is returned unchanged and unallocated.
pub fn map_private_use(s: &str) -> Cow<'_, str> {
    if !s.chars().any(|c| (PUA_FIRST..=PUA_LAST).contains(&c)) {
        return Cow::Borrowed(s);
    }
    Cow::Owned(
        s.chars()
            .map(|c| {
                if (PUA_FIRST..=PUA_LAST).contains(&c) {
                    wingdings_char((c as u32 - 0xF000) as u8).unwrap_or(c)
                } else {
                    c
                }
            })
            .collect(),
    )
}

/// Symbol fonts: their letter slots hold pictures, so they must only be used
/// where a run names them, never as a fallback for ordinary text.
pub fn is_symbol_font(family: &str) -> bool {
    let f = family.trim().to_ascii_lowercase();
    f.starts_with("wingdings")
        || f.starts_with("webdings")
        || f == "symbol"
        || f.starts_with("marlett")
        || f.starts_with("bookshelf symbol")
        || f.starts_with("mt extra")
        || f.contains("dingbats")
        || f.contains("ornaments")
}

/// Code points that are never drawn: variation selectors (emoji or text
/// style), zero-width spaces and joiners, the byte-order mark. The run's font
/// rarely has them, and a fallback font can map them to a visible placeholder
/// box, so previews leave them out. Extracted text keeps them.
pub fn is_invisible_format(c: char) -> bool {
    matches!(c, '\u{FE00}'..='\u{FE0F}' | '\u{E0100}'..='\u{E01EF}' | '\u{200B}'..='\u{200D}' | '\u{2060}' | '\u{FEFF}')
}

/// Text as the preview draws it: Wingdings private-use codes translated
/// (unless the run names a symbol font that can draw them) and invisible
/// format characters removed.
pub fn for_preview(s: &str, run_font_is_symbol: bool) -> Cow<'_, str> {
    let mapped = if run_font_is_symbol { Cow::Borrowed(s) } else { map_private_use(s) };
    if mapped.chars().any(is_invisible_format) {
        Cow::Owned(mapped.chars().filter(|c| !is_invisible_format(*c)).collect())
    } else {
        mapped
    }
}
