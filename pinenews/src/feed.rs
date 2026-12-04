//! Lightweight RSS 2.0 / Atom / RDF XML parser and bounded parallel fetcher.

use crate::sources::{SourceMeta, SOURCES};
use serde::{Deserialize, Serialize};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_ITEMS_PER_FEED: usize = 20;
const FETCH_WORKERS: usize = 10;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FeedArticle {
    pub source_id: String,
    pub title: String,
    pub url: String,
    pub snippet: String,
    pub published_ts: i64,
}

#[derive(Debug, Clone)]
pub struct FetchReport {
    pub articles: Vec<FeedArticle>,
    pub feeds_ok: usize,
    pub feeds_total: usize,
    pub fetched_ts: i64,
}

pub fn now_epoch_secs() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// Fetch all configured feeds in parallel via `curl`, capped at `MAX_ITEMS_PER_FEED` items each.
pub fn fetch_all_feeds() -> FetchReport {
    if std::env::var("PINENEWS_FIXTURE_MODE").is_ok_and(|v| v == "1") {
        let articles = build_fixture_articles(now_epoch_secs());
        return FetchReport {
            articles,
            feeds_ok: 12,
            feeds_total: SOURCES.len(),
            fetched_ts: now_epoch_secs(),
        };
    }

    let next_idx = Arc::new(Mutex::new(0usize));
    let out_articles = Arc::new(Mutex::new(Vec::<FeedArticle>::with_capacity(380)));
    let ok_count = Arc::new(Mutex::new(0usize));

    let mut handles = Vec::with_capacity(FETCH_WORKERS);
    for _ in 0..FETCH_WORKERS {
        let idx_ref = next_idx.clone();
        let art_ref = out_articles.clone();
        let ok_ref = ok_count.clone();
        handles.push(thread::spawn(move || loop {
            let idx = {
                let mut g = idx_ref.lock().unwrap();
                let cur = *g;
                if cur >= SOURCES.len() {
                    break;
                }
                *g += 1;
                cur
            };
            let src = &SOURCES[idx];
            if let Some(items) = fetch_single_feed(src) {
                if !items.is_empty() {
                    *ok_ref.lock().unwrap() += 1;
                    art_ref.lock().unwrap().extend(items);
                }
            }
        }));
    }

    for h in handles {
        let _ = h.join();
    }

    let articles = out_articles.lock().unwrap().clone();
    let feeds_ok = *ok_count.lock().unwrap();
    FetchReport {
        articles,
        feeds_ok,
        feeds_total: SOURCES.len(),
        fetched_ts: now_epoch_secs(),
    }
}

fn fetch_single_feed(src: &SourceMeta) -> Option<Vec<FeedArticle>> {
    let out = Command::new("/usr/bin/curl")
        .args([
            "-fsSL",
            "--compressed",
            "--max-time",
            "7",
            "--connect-timeout",
            "4",
            "-A",
            "Mozilla/5.0 PineNews/1.0",
            src.feed_url,
        ])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
        .ok()?;
    if !out.status.success() || out.stdout.is_empty() {
        return None;
    }
    let xml = String::from_utf8_lossy(&out.stdout);
    Some(parse_feed_xml(&xml, src.id, now_epoch_secs()))
}

/// Parse RSS 2.0 `<item>`, RDF `<item>`, or Atom `<entry>` blocks cleanly.
pub fn parse_feed_xml(xml: &str, source_id: &str, fallback_ts: i64) -> Vec<FeedArticle> {
    let mut articles = Vec::new();
    let mut blocks = extract_blocks(xml, "<item", "</item>");
    let is_atom = blocks.is_empty();
    if is_atom {
        blocks = extract_blocks(xml, "<entry", "</entry>");
    }

    for blk in blocks.into_iter().take(MAX_ITEMS_PER_FEED) {
        let raw_title = extract_tag_text(blk, "title").unwrap_or_default();
        let title = collapse_whitespace(&strip_html_tags(&decode_xml_text(&raw_title)));
        if title.len() < 8 {
            continue;
        }

        let url = extract_link(blk, is_atom)
            .map(|u| decode_entities(&u).trim().to_string())
            .unwrap_or_default();
        if !url.starts_with("http://") && !url.starts_with("https://") {
            continue;
        }

        let raw_desc = extract_tag_text(blk, "description")
            .or_else(|| extract_tag_text(blk, "summary"))
            .or_else(|| extract_tag_text(blk, "content"))
            .unwrap_or_default();
        let snippet_clean = collapse_whitespace(&strip_html_tags(&decode_xml_text(&raw_desc)));
        let snippet = truncate_chars(&snippet_clean, 220);

        let date_str = extract_tag_text(blk, "pubDate")
            .or_else(|| extract_tag_text(blk, "updated"))
            .or_else(|| extract_tag_text(blk, "published"))
            .or_else(|| extract_tag_text(blk, "dc:date"))
            .unwrap_or_default();
        let published_ts = parse_timestamp(&decode_xml_text(&date_str)).unwrap_or(fallback_ts);

        articles.push(FeedArticle {
            source_id: source_id.to_string(),
            title,
            url,
            snippet,
            published_ts,
        });
    }
    articles
}

fn extract_blocks<'a>(xml: &'a str, open_prefix: &str, close_tag: &str) -> Vec<&'a str> {
    let mut blocks = Vec::new();
    let mut cursor = 0usize;
    while let Some(rel_start) = xml[cursor..].find(open_prefix) {
        let abs_start = cursor + rel_start;
        let after_prefix = &xml[abs_start + open_prefix.len()..];
        // Ensure exact tag boundary ('>' or whitespace) so "<item" doesn't match "<items"
        let valid_boundary = after_prefix
            .chars()
            .next()
            .is_some_and(|c| c == '>' || c.is_ascii_whitespace());
        if !valid_boundary {
            cursor = abs_start + open_prefix.len();
            continue;
        }
        let Some(tag_end) = xml[abs_start..].find('>') else {
            break;
        };
        let body_start = abs_start + tag_end + 1;
        let Some(rel_close) = xml[body_start..].find(close_tag) else {
            break;
        };
        let body_end = body_start + rel_close;
        blocks.push(&xml[body_start..body_end]);
        cursor = body_end + close_tag.len();
        if blocks.len() >= MAX_ITEMS_PER_FEED * 2 {
            break;
        }
    }
    blocks
}

fn extract_tag_text<'a>(block: &'a str, tag: &str) -> Option<&'a str> {
    let open = format!("<{tag}");
    let close = format!("</{tag}>");
    let mut pos = 0usize;
    while let Some(rel) = block[pos..].find(&open) {
        let start = pos + rel;
        let rest = &block[start + open.len()..];
        let mut chars = rest.chars();
        let next = chars.next();
        if next != Some('>') && !next.is_some_and(|c| c.is_ascii_whitespace()) {
            pos = start + open.len();
            continue;
        }
        let gt_rel = block[start..].find('>')?;
        if start + gt_rel > start && block.as_bytes()[start + gt_rel - 1] == b'/' {
            return None;
        }
        let body_start = start + gt_rel + 1;
        let body_end = block[body_start..].find(&close)? + body_start;
        return Some(&block[body_start..body_end]);
    }
    None
}

fn extract_link(block: &str, prefer_atom_attr: bool) -> Option<String> {
    if !prefer_atom_attr {
        if let Some(txt) = extract_tag_text(block, "link") {
            let clean = decode_xml_text(txt).trim().to_string();
            if clean.starts_with("http://") || clean.starts_with("https://") {
                return Some(clean);
            }
        }
    }
    // Scan `<link ... href="...">` attributes (Atom / mixed feeds)
    let mut pos = 0usize;
    let mut fallback_href: Option<String> = None;
    while let Some(rel) = block[pos..].find("<link") {
        let start = pos + rel;
        let Some(gt_rel) = block[start..].find('>') else {
            break;
        };
        let tag_str = &block[start..start + gt_rel + 1];
        if let Some(href) = extract_attr(tag_str, "href") {
            if href.starts_with("http://") || href.starts_with("https://") {
                if tag_str.contains("alternate") || !tag_str.contains("rel=") {
                    return Some(href);
                }
                if fallback_href.is_none() {
                    fallback_href = Some(href);
                }
            }
        }
        pos = start + gt_rel + 1;
    }
    if fallback_href.is_some() {
        return fallback_href;
    }
    if prefer_atom_attr {
        if let Some(txt) = extract_tag_text(block, "link") {
            let clean = decode_xml_text(txt).trim().to_string();
            if clean.starts_with("http://") || clean.starts_with("https://") {
                return Some(clean);
            }
        }
    }
    None
}

fn extract_attr(tag: &str, attr: &str) -> Option<String> {
    for quote in ['"', '\''] {
        let pat = format!("{attr}={quote}");
        if let Some(idx) = tag.find(&pat) {
            let val_start = idx + pat.len();
            if let Some(end_rel) = tag[val_start..].find(quote) {
                return Some(tag[val_start..val_start + end_rel].to_string());
            }
        }
    }
    None
}

fn decode_xml_text(raw: &str) -> String {
    let t = raw.trim();
    if let Some(inner) = t.strip_prefix("<![CDATA[") {
        if let Some(body) = inner.strip_suffix("]]>") {
            return body.to_string();
        }
    }
    decode_entities(t)
}

fn decode_entities(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut i = 0usize;
    while let Some(rel) = s[i..].find('&') {
        out.push_str(&s[i..i + rel]);
        let amp = i + rel;
        if let Some(semi_rel) = s[amp..].find(';') {
            if semi_rel <= 10 {
                let ent = &s[amp + 1..amp + semi_rel];
                let replaced = match ent {
                    "amp" => Some('&'),
                    "lt" => Some('<'),
                    "gt" => Some('>'),
                    "quot" => Some('"'),
                    "apos" => Some('\''),
                    "nbsp" => Some(' '),
                    "ndash" => Some('–'),
                    "mdash" => Some('—'),
                    "lsquo" | "rsquo" => Some('\''),
                    "ldquo" | "rdquo" => Some('"'),
                    _ if ent.starts_with("#x") || ent.starts_with("#X") => {
                        u32::from_str_radix(&ent[2..], 16).ok().and_then(char::from_u32)
                    }
                    _ if ent.starts_with('#') => ent[1..].parse::<u32>().ok().and_then(char::from_u32),
                    _ => None,
                };
                if let Some(ch) = replaced {
                    out.push(ch);
                    i = amp + semi_rel + 1;
                    continue;
                }
            }
        }
        out.push('&');
        i = amp + 1;
    }
    out.push_str(&s[i..]);
    out
}

fn strip_html_tags(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut in_tag = false;
    for ch in s.chars() {
        match ch {
            '<' => in_tag = true,
            '>' => {
                in_tag = false;
                out.push(' ');
            }
            _ if !in_tag => out.push(ch),
            _ => {}
        }
    }
    decode_entities(&out)
}

fn collapse_whitespace(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut prev_ws = true;
    for ch in s.chars() {
        if ch.is_whitespace() {
            if !prev_ws {
                out.push(' ');
                prev_ws = true;
            }
        } else {
            out.push(ch);
            prev_ws = false;
        }
    }
    out.trim().to_string()
}

fn truncate_chars(s: &str, max_chars: usize) -> String {
    let count = s.chars().count();
    if count <= max_chars {
        return s.to_string();
    }
    let mut out: String = s.chars().take(max_chars).collect();
    if let Some(sp) = out.rfind(' ') {
        if sp > max_chars / 2 {
            out.truncate(sp);
        }
    }
    out.push('…');
    out
}

/// Parse RFC 2822 (`Tue, 03 Dec 2026 14:22:00 +0000`) or ISO-8601 (`2026-12-03T14:22:00Z`) timestamps.
pub fn parse_timestamp(raw: &str) -> Option<i64> {
    let s = raw.trim();
    if s.is_empty() {
        return None;
    }
    // ISO-8601: YYYY-MM-DDTHH:MM:SS...
    if s.len() >= 19 && s.as_bytes()[4] == b'-' && s.as_bytes()[7] == b'-' {
        let year: i64 = s[0..4].parse().ok()?;
        let month: i64 = s[5..7].parse().ok()?;
        let day: i64 = s[8..10].parse().ok()?;
        let hour: i64 = s[11..13].parse().ok()?;
        let min: i64 = s[14..16].parse().ok()?;
        let sec: i64 = s[17..19].parse().ok()?;
        let mut ts = ymd_hms_to_unix(year, month, day, hour, min, sec)?;
        let rest = &s[19..];
        let tz_part = rest.trim_start_matches(|c: char| c == '.' || c.is_ascii_digit());
        if tz_part.starts_with('+') || tz_part.starts_with('-') {
            if let Some(off) = parse_tz_offset(tz_part) {
                ts -= off;
            }
        }
        return Some(ts);
    }

    // RFC 2822: optional "Day, " followed by "DD Mon YYYY HH:MM[:SS] [TZ]"
    let no_day = s.split_once(',').map(|(_, r)| r).unwrap_or(s).trim();
    let parts: Vec<&str> = no_day.split_whitespace().collect();
    if parts.len() < 4 {
        return None;
    }
    let day: i64 = parts[0].parse().ok()?;
    let month = month_str_to_num(parts[1])?;
    let mut year: i64 = parts[2].parse().ok()?;
    if year < 100 {
        year += 2000;
    }
    let hms: Vec<&str> = parts[3].split(':').collect();
    if hms.len() < 2 {
        return None;
    }
    let hour: i64 = hms[0].parse().ok()?;
    let min: i64 = hms[1].parse().ok()?;
    let sec: i64 = hms.get(2).and_then(|v| v.parse().ok()).unwrap_or(0);
    let mut ts = ymd_hms_to_unix(year, month, day, hour, min, sec)?;
    if let Some(tz) = parts.get(4) {
        if let Some(off) = parse_tz_offset(tz) {
            ts -= off;
        }
    }
    Some(ts)
}

fn month_str_to_num(m: &str) -> Option<i64> {
    match m.to_ascii_lowercase().as_str() {
        "jan" | "january" => Some(1),
        "feb" | "february" => Some(2),
        "mar" | "march" => Some(3),
        "apr" | "april" => Some(4),
        "may" => Some(5),
        "jun" | "june" => Some(6),
        "jul" | "july" => Some(7),
        "aug" | "august" => Some(8),
        "sep" | "sept" | "september" => Some(9),
        "oct" | "october" => Some(10),
        "nov" | "november" => Some(11),
        "dec" | "december" => Some(12),
        _ => None,
    }
}

fn parse_tz_offset(tz: &str) -> Option<i64> {
    let t = tz.trim();
    match t.to_ascii_uppercase().as_str() {
        "Z" | "UTC" | "GMT" => return Some(0),
        "EST" => return Some(-5 * 3600),
        "EDT" => return Some(-4 * 3600),
        "CST" => return Some(-6 * 3600),
        "CDT" => return Some(-5 * 3600),
        "PST" => return Some(-8 * 3600),
        "PDT" => return Some(-7 * 3600),
        _ => {}
    }
    let sign = if t.starts_with('-') {
        -1i64
    } else if t.starts_with('+') {
        1i64
    } else {
        return None;
    };
    let digits: String = t[1..].chars().filter(|c| c.is_ascii_digit()).take(4).collect();
    if digits.len() < 4 {
        return None;
    }
    let hh: i64 = digits[0..2].parse().ok()?;
    let mm: i64 = digits[2..4].parse().ok()?;
    Some(sign * (hh * 3600 + mm * 60))
}

fn ymd_hms_to_unix(year: i64, month: i64, day: i64, hour: i64, min: i64, sec: i64) -> Option<i64> {
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) {
        return None;
    }
    // Howard Hinnant's civil-from-days inverse algorithm
    let y = year - if month <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let m_adj = month + if month > 2 { -3 } else { 9 };
    let doy = (153 * m_adj + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146097 + doe - 719468;
    Some(days * 86400 + hour * 3600 + min * 60 + sec)
}

/// Deterministic multi-source news articles for offline verification and `--smoke-test`.
pub fn build_fixture_articles(now: i64) -> Vec<FeedArticle> {
    vec![
        // Story 1: Balanced (covered across Left, Center, Right)
        FeedArticle {
            source_id: "bbc".to_string(),
            title: "European Central Bank cuts interest rates amid cooling inflation".to_string(),
            url: "https://www.bbc.com/news/example-ecb-rates".to_string(),
            snippet: "Policymakers lowered borrowing costs by a quarter point as eurozone price growth slowed.".to_string(),
            published_ts: now - 1800,
        },
        FeedArticle {
            source_id: "guardian".to_string(),
            title: "European Central Bank lowers interest rates to support slowing eurozone economy".to_string(),
            url: "https://www.theguardian.com/business/example-ecb".to_string(),
            snippet: "Interest rates cut across eurozone countries after inflation eased toward target.".to_string(),
            published_ts: now - 2100,
        },
        FeedArticle {
            source_id: "wsj".to_string(),
            title: "European Central Bank trims interest rates as eurozone inflation cools".to_string(),
            url: "https://www.wsj.com/world/europe/example-ecb".to_string(),
            snippet: "Central bank officials signal cautious pace after quarter-point interest rate cut.".to_string(),
            published_ts: now - 1500,
        },
        FeedArticle {
            source_id: "fox".to_string(),
            title: "European Central Bank slashes interest rates amid inflation slowdown".to_string(),
            url: "https://www.foxnews.com/world/example-ecb".to_string(),
            snippet: "European central bankers trimmed borrowing rates again as growth stalls.".to_string(),
            published_ts: now - 1200,
        },
        // Story 2: Right Blindspot (covered heavily by Left/LeanLeft & Center, ignored by Right)
        FeedArticle {
            source_id: "mother_jones".to_string(),
            title: "Offshore wind subsidies boost Atlantic grid reliability report shows".to_string(),
            url: "https://www.motherjones.com/environment/example-wind".to_string(),
            snippet: "Independent energy researchers detail coastal wind expansion and transmission upgrades.".to_string(),
            published_ts: now - 2400,
        },
        FeedArticle {
            source_id: "intercept".to_string(),
            title: "Atlantic offshore wind report highlights coastal grid stability gains".to_string(),
            url: "https://theintercept.com/example-wind-grid".to_string(),
            snippet: "Transmission study finds offshore wind turbines stabilized peak winter power prices.".to_string(),
            published_ts: now - 2700,
        },
        FeedArticle {
            source_id: "npr".to_string(),
            title: "Offshore wind study finds Atlantic coastal grid reliability improved".to_string(),
            url: "https://www.npr.org/example-wind".to_string(),
            snippet: "Report tracks winter demand alongside newly commissioned Atlantic offshore wind capacity.".to_string(),
            published_ts: now - 2200,
        },
        // Story 3: Left Blindspot (covered by LeanRight/Right, ignored by Left)
        FeedArticle {
            source_id: "nypost".to_string(),
            title: "Border patrol audit uncovers freight rail checkpoint backlog in Texas".to_string(),
            url: "https://nypost.com/example-border-rail".to_string(),
            snippet: "Federal audit cites staffing shortages and inspection delays at southern rail crossings.".to_string(),
            published_ts: now - 3200,
        },
        FeedArticle {
            source_id: "wash_examiner".to_string(),
            title: "Texas freight rail checkpoint audit reveals border inspection backlog".to_string(),
            url: "https://www.washingtonexaminer.com/example-rail".to_string(),
            snippet: "Inspectors found weeks-long screening delays for southbound commercial rail freight.".to_string(),
            published_ts: now - 3000,
        },
        FeedArticle {
            source_id: "dailywire".to_string(),
            title: "Audit flags major freight rail checkpoint backlog at Texas border".to_string(),
            url: "https://www.dailywire.com/example-rail-audit".to_string(),
            snippet: "Report warns customs delays disrupted cross-border freight rail corridors in Texas.".to_string(),
            published_ts: now - 2900,
        },
        // Story 4: Single-source Center report
        FeedArticle {
            source_id: "dw".to_string(),
            title: "Alpine glacier observatory deploys autonomous seismic sensors for landslide warning".to_string(),
            url: "https://www.dw.com/en/example-alpine-sensors".to_string(),
            snippet: "Geologists installed solar-powered monitoring stations across high permafrost ridges.".to_string(),
            published_ts: now - 3600,
        },
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_rss_and_atom_with_entities() {
        let rss = r#"<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item>
            <title><![CDATA[Central Bank &amp; Treasury Meet Over Inflation]]></title>
            <link>https://example.com/rss-story</link>
            <description>&lt;p&gt;Finance leaders discussed &#8217;26 growth.&lt;/p&gt;</description>
            <pubDate>Thu, 03 Dec 2026 20:00:00 +0000</pubDate>
          </item>
        </channel></rss>"#;
        let items = parse_feed_xml(rss, "bbc", 100);
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].title, "Central Bank & Treasury Meet Over Inflation");
        assert_eq!(items[0].url, "https://example.com/rss-story");
        assert!(items[0].snippet.contains("Finance leaders"));
        assert!(items[0].published_ts > 1_700_000_000);

        let atom = r#"<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Satellite Launch Clears Coastal Weather Window</title>
            <link rel="alternate" href="https://example.com/atom-story" />
            <summary>Rocket lifted off cleanly at dawn.</summary>
            <updated>2026-12-03T21:15:30Z</updated>
          </entry>
        </feed>"#;
        let atom_items = parse_feed_xml(atom, "guardian", 100);
        assert_eq!(atom_items.len(), 1);
        assert_eq!(atom_items[0].url, "https://example.com/atom-story");
        assert!(atom_items[0].published_ts > items[0].published_ts);
    }
}
