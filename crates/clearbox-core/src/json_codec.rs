//! Minimal, zero-dependency JSON encoding helpers for ClearBox IPC.

pub fn escape_json(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

pub fn json_string_array(items: &[String]) -> String {
    let inner: Vec<String> = items.iter().map(|s| escape_json(s)).collect();
    format!("[{}]", inner.join(","))
}

pub fn json_str_slice_array(items: &[&str]) -> String {
    let inner: Vec<String> = items.iter().map(|s| escape_json(s)).collect();
    format!("[{}]", inner.join(","))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escapes_special_chars() {
        assert_eq!(escape_json("a\"b\\c\nd"), "\"a\\\"b\\\\c\\nd\"");
    }
}
