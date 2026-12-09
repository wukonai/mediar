//! Decoding Whisper token ids to text from the model's `tokenizer.json` (byte-level BPE: each
//! vocabulary entry is a string of "printable" stand-in characters, one per byte, using the
//! GPT-2 byte↔unicode table; special tokens are listed separately as added tokens).
//!
//! Only decoding is needed (Whisper produces tokens; we never encode text), so the BPE merges are
//! not used.

use std::collections::HashMap;

use crate::SpeechError;

/// Generous ceiling above every published Whisper vocabulary, before allocating a dense id table.
const MAX_VOCAB_ID: u64 = 1_000_000;

pub struct Tokenizer {
    /// Bytes of each regular token, by id.
    bytes: Vec<Vec<u8>>,
    /// Special (added) tokens by content and by id.
    special: HashMap<String, u32>,
    special_by_id: HashMap<u32, String>,
    pub eot: u32,
    pub sot: u32,
    pub transcribe: u32,
    pub translate: Option<u32>,
    pub no_timestamps: u32,
    pub no_speech: Option<u32>,
    /// `<|0.00|>`; every later id is a timestamp in 0.02 s steps.
    pub timestamp_begin: u32,
    /// Language tokens (`"en"` → id), multilingual models only.
    pub languages: Vec<(String, u32)>,
}

/// GPT-2's byte → printable character table, inverted.
fn unicode_to_byte() -> HashMap<char, u8> {
    let mut bs: Vec<u32> = (b'!' as u32..=b'~' as u32).chain(0xA1..=0xAC).chain(0xAE..=0xFF).collect();
    let mut cs = bs.clone();
    let mut n = 0;
    for b in 0..256u32 {
        if !bs.contains(&b) {
            bs.push(b);
            cs.push(256 + n);
            n += 1;
        }
    }
    bs.iter().zip(&cs).map(|(&b, &c)| (char::from_u32(c).expect("valid"), b as u8)).collect()
}

impl Tokenizer {
    pub fn from_json(json: &str) -> Result<Self, SpeechError> {
        let bad = |m: &str| SpeechError::Model(format!("tokenizer.json: {m}"));
        let v: serde_json::Value = serde_json::from_str(json).map_err(|e| bad(&e.to_string()))?;
        let vocab = v["model"]["vocab"].as_object().ok_or_else(|| bad("no model.vocab"))?;
        let table = unicode_to_byte();
        let max = vocab.values().filter_map(|x| x.as_u64()).max().unwrap_or(0);
        if max > MAX_VOCAB_ID {
            return Err(bad("vocab id is too large"));
        }
        let max = usize::try_from(max).map_err(|_| bad("vocab id is too large"))?;
        let mut bytes = vec![Vec::new(); max + 1];
        for (tok, id) in vocab {
            let id = id.as_u64().ok_or_else(|| bad("vocab id"))? as usize;
            bytes[id] = tok.chars().filter_map(|c| table.get(&c).copied()).collect();
        }
        let mut special = HashMap::new();
        let mut special_by_id = HashMap::new();
        for a in v["added_tokens"].as_array().ok_or_else(|| bad("no added_tokens"))? {
            let (Some(id), Some(c)) = (a["id"].as_u64(), a["content"].as_str()) else { continue };
            special.insert(c.to_string(), id as u32);
            special_by_id.insert(id as u32, c.to_string());
        }
        let get = |k: &str| special.get(k).copied();
        let need = |k: &str| get(k).ok_or_else(|| bad(&format!("no {k}")));
        let sot = need("<|startoftranscript|>")?;
        let translate = get("<|translate|>");
        let mut languages: Vec<(String, u32)> = special
            .iter()
            .filter(|(k, id)| **id > sot && translate.is_none_or(|t| **id < t) && k.starts_with("<|") && k.ends_with("|>"))
            .map(|(k, id)| (k[2..k.len() - 2].to_string(), *id))
            .collect();
        languages.sort_by_key(|x| x.1);
        Ok(Self {
            eot: need("<|endoftext|>")?,
            sot,
            transcribe: need("<|transcribe|>")?,
            translate,
            no_timestamps: need("<|notimestamps|>")?,
            no_speech: get("<|nospeech|>").or_else(|| get("<|nocaptions|>")),
            timestamp_begin: need("<|0.00|>")?,
            languages,
            bytes,
            special,
            special_by_id,
        })
    }

    pub fn multilingual(&self) -> bool {
        !self.languages.is_empty()
    }

    pub fn language_token(&self, code: &str) -> Option<u32> {
        self.languages.iter().find(|(c, _)| c == code).map(|x| x.1)
    }

    pub fn is_timestamp(&self, id: u32) -> bool {
        id >= self.timestamp_begin
    }

    /// Bytes of a regular token (empty for special tokens).
    pub fn token_bytes(&self, id: u32) -> &[u8] {
        if self.special_by_id.contains_key(&id) {
            return &[];
        }
        self.bytes.get(id as usize).map(Vec::as_slice).unwrap_or(&[])
    }

    pub fn decode(&self, ids: &[u32]) -> String {
        let b: Vec<u8> = ids.iter().flat_map(|&i| self.token_bytes(i).iter().copied()).collect();
        String::from_utf8_lossy(&b).into_owned()
    }

    /// Ids of all special tokens that must never be sampled as text (everything special except
    /// end-of-text and the timestamps).
    pub fn non_text_specials(&self) -> Vec<u32> {
        self.special.values().copied().filter(|&id| id != self.eot && id < self.timestamp_begin).collect()
    }
}

/// Group text tokens into words: a token whose text starts with a space starts a new word;
/// punctuation-only tokens join the word before them (opening quotes/brackets the word after).
/// mediar: Chinese, Japanese and Korean are written without spaces, so a token that begins a CJK
/// character, or that follows CJK text, also starts a new word ([`cjk_break`]); otherwise a whole
/// sentence was one word with one time, and captions made from it could not be timed per character.
/// Returns (word text, token index range).
pub fn group_words(tok: &Tokenizer, ids: &[u32]) -> Vec<(String, std::ops::Range<usize>)> {
    let mut groups: Vec<(Vec<u8>, std::ops::Range<usize>)> = Vec::new();
    let mut pending_open: Option<(Vec<u8>, usize)> = None;
    for (i, &id) in ids.iter().enumerate() {
        let b = tok.token_bytes(id);
        if b.is_empty() {
            continue;
        }
        let text = String::from_utf8_lossy(b);
        let trimmed = text.trim();
        let starts_space = b[0] == b' ';
        let punct = !trimmed.is_empty() && trimmed.chars().all(|c| c.is_ascii_punctuation() || "“”‘’«»¿¡…。，！？：、".contains(c));
        let opening = punct && trimmed.chars().all(|c| "\"'“‘¿¡([{«-".contains(c)) && starts_space;
        if opening {
            let start = pending_open.as_ref().map(|p| p.1).unwrap_or(i);
            let mut acc = pending_open.take().map(|p| p.0).unwrap_or_default();
            acc.extend_from_slice(b);
            pending_open = Some((acc, start));
            continue;
        }
        if let Some((mut pre, start)) = pending_open.take() {
            pre.extend_from_slice(b);
            groups.push((pre, start..i + 1));
            continue;
        }
        match groups.last_mut() {
            Some(g) if !starts_space && (punct || !cjk_break(&g.0, b)) => {
                g.0.extend_from_slice(b);
                g.1.end = i + 1;
            }
            Some(g) if punct => {
                // " ," style punctuation with a space still belongs to the previous word
                g.0.extend_from_slice(b);
                g.1.end = i + 1;
            }
            _ => groups.push((b.to_vec(), i..i + 1)),
        }
    }
    if let Some((pre, start)) = pending_open {
        groups.push((pre, start..ids.len()));
    }
    groups.into_iter().map(|(b, r)| (String::from_utf8_lossy(&b).trim().to_string(), r)).filter(|(t, _)| !t.is_empty()).collect()
}

/// mediar: whether the token `next` starts a new word after the bytes `prev` because of CJK text:
/// it begins a CJK character, or `prev` ends with CJK text or CJK punctuation. A token that begins
/// with UTF-8 continuation bytes only finishes the character the previous token began, so it stays.
fn cjk_break(prev: &[u8], next: &[u8]) -> bool {
    use filmcraft_project::transcript::{is_cjk, is_cjk_punct};
    let Some(&first) = next.first() else { return false };
    if (0x80..0xC0).contains(&first) {
        return false;
    }
    let len = match first {
        0x00..=0x7F => 1,
        0xC0..=0xDF => 2,
        0xE0..=0xEF => 3,
        _ => 4,
    };
    let starts = next.get(..len).and_then(|c| std::str::from_utf8(c).ok()).and_then(|c| c.chars().next()).is_some_and(is_cjk);
    let ends = String::from_utf8_lossy(prev).chars().next_back().is_some_and(|c| is_cjk(c) || is_cjk_punct(c));
    starts || ends
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A tokenizer whose vocabulary is exactly `tokens` (ids 0…), written the way tokenizer.json
    /// writes byte-level BPE entries.
    fn tiny(tokens: &[&[u8]]) -> Tokenizer {
        let to_char: HashMap<u8, char> = unicode_to_byte().into_iter().map(|(c, b)| (b, c)).collect();
        let vocab: serde_json::Map<String, serde_json::Value> =
            tokens.iter().enumerate().map(|(i, b)| (b.iter().map(|x| to_char[x]).collect::<String>(), serde_json::json!(i))).collect();
        let added: Vec<serde_json::Value> = ["<|endoftext|>", "<|startoftranscript|>", "<|transcribe|>", "<|notimestamps|>", "<|0.00|>"]
            .iter()
            .enumerate()
            .map(|(i, c)| serde_json::json!({"id": 1000 + i, "content": c}))
            .collect();
        Tokenizer::from_json(&serde_json::json!({"model": {"vocab": vocab}, "added_tokens": added}).to_string()).unwrap()
    }

    /// mediar: CJK text splits into words at every character (or multi-character token), a
    /// character split over two tokens stays one word, punctuation joins the word before it, and
    /// digits, Latin words and spaced words around CJK text are words of their own.
    #[test]
    fn cjk_text_is_split_into_words() {
        let lao = "老".as_bytes();
        let t = tiny(&["这个".as_bytes(), "叫".as_bytes(), &lao[..2], &lao[2..], "黄的".as_bytes(), "，".as_bytes(), b"11", "月".as_bytes(), b"AI", b" the"]);
        let words: Vec<(String, std::ops::Range<usize>)> = group_words(&t, &[0, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
        let texts: Vec<&str> = words.iter().map(|w| w.0.as_str()).collect();
        assert_eq!(texts, ["这个", "叫", "老", "黄的，", "11", "月", "AI", "the"]);
        assert_eq!(words[2].1, 2..4, "the character split over two tokens is one word with both tokens");
        assert_eq!(words[3].1, 4..6);
        // Latin text keeps the old behaviour: a word starts at a token beginning with a space
        let t = tiny(&[b" hello", b"wor", b"ld", b",", b" again"]);
        let texts: Vec<String> = group_words(&t, &[0, 1, 2, 3, 4]).into_iter().map(|w| w.0).collect();
        assert_eq!(texts, ["helloworld,", "again"]);
    }

    #[test]
    fn sparse_huge_vocab_id_is_rejected_before_allocation() {
        let json = format!(r#"{{"model":{{"vocab":{{"x":{}}}}},"added_tokens":[]}}"#, MAX_VOCAB_ID + 1);
        let error = match Tokenizer::from_json(&json) {
            Err(error) => error,
            Ok(_) => panic!("huge sparse vocabulary was accepted"),
        };
        assert!(error.to_string().contains("vocab id is too large"));
    }
}
