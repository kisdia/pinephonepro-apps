//! Story clustering, bias breakdown, ownership aggregation, blindspot detection, and disk cache.

use crate::feed::{now_epoch_secs, FeedArticle};
use crate::sources::{find_source, BiasRating, OwnershipKind, SourceMeta};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::env;
use std::fs;
use std::path::PathBuf;

const MAX_FRONT_STORIES: usize = 80;
const CLUSTER_WINDOW_SECS: i64 = 72 * 3600;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BlindspotKind {
    LeftBlindspot,
    RightBlindspot,
    Balanced,
    None,
}

impl BlindspotKind {
    pub fn badge_label(self) -> Option<&'static str> {
        match self {
            Self::LeftBlindspot => Some("Left Blindspot"),
            Self::RightBlindspot => Some("Right Blindspot"),
            Self::Balanced => Some("Balanced"),
            Self::None => None,
        }
    }

    pub fn is_blindspot(self) -> bool {
        matches!(self, Self::LeftBlindspot | Self::RightBlindspot)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SourceCoverage {
    pub source_id: String,
    pub source_name: String,
    pub bias: BiasRating,
    pub owner: String,
    pub ownership_kind: OwnershipKind,
    pub country: String,
    pub headline: String,
    pub snippet: String,
    pub url: String,
    pub published_ts: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OwnershipBucket {
    pub kind: OwnershipKind,
    pub count: usize,
    pub outlets: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StoryCluster {
    pub id: String,
    pub headline: String,
    pub summary: String,
    pub latest_ts: i64,
    pub articles: Vec<SourceCoverage>,
    /// Counts across [Left, LeanLeft, Center, LeanRight, Right]
    pub bias_counts: [usize; 5],
    /// Coarse percentages [Left-side, Center, Right-side] summing to 100
    pub bucket_pcts: [u8; 3],
    pub blindspot: BlindspotKind,
    pub ownership_summary: Vec<OwnershipBucket>,
    pub owner_concentration_note: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CachedFeedState {
    pub fetched_ts: i64,
    pub feeds_ok: usize,
    pub feeds_total: usize,
    pub stories: Vec<StoryCluster>,
}

fn tokenize(text: &str) -> HashSet<String> {
    const STOP: &[&str] = &[
        "the", "and", "for", "that", "with", "this", "from", "are", "was", "were", "will",
        "have", "has", "had", "not", "but", "into", "over", "after", "about", "amid", "new",
        "says", "say", "said", "could", "would", "should", "what", "when", "where", "who",
        "why", "how", "more", "than", "their", "they", "them", "its", "out", "all", "can",
        "may", "you", "your", "his", "her", "she", "one", "two", "top", "news", "live",
        "watch", "read", "report", "reports", "updates", "update", "breaking", "world",
        "shows", "show", "finds", "find", "still", "just", "now", "year", "years", "week",
    ];
    let stop_set: HashSet<&str> = STOP.iter().copied().collect();
    let mut toks = HashSet::new();
    for raw in text.split(|c: char| !c.is_alphanumeric()) {
        let low = raw.to_ascii_lowercase();
        if low.len() >= 3 && !stop_set.contains(low.as_str()) {
            toks.insert(normalize_stem(&low));
        }
    }
    toks
}

fn normalize_stem(w: &str) -> String {
    if w.len() > 5 && w.ends_with("ing") {
        w[..w.len() - 3].to_string()
    } else if w.len() > 5 && w.ends_with("ies") {
        format!("{}y", &w[..w.len() - 3])
    } else if w.len() > 4 && w.ends_with("es") {
        w[..w.len() - 2].to_string()
    } else if w.len() > 4 && w.ends_with('s') && !w.ends_with("ss") {
        w[..w.len() - 1].to_string()
    } else {
        w.to_string()
    }
}

struct DocVec<'a> {
    article: &'a FeedArticle,
    meta: &'static SourceMeta,
    title_toks: HashSet<String>,
    all_toks: HashSet<String>,
}

struct DraftCluster<'a> {
    docs: Vec<DocVec<'a>>,
    merged_title_toks: HashSet<String>,
    latest_ts: i64,
}

/// Cluster raw articles from multiple sources into ranked stories with bias, ownership, and blindspots.
pub fn build_story_clusters(articles: &[FeedArticle]) -> Vec<StoryCluster> {
    let mut prepared: Vec<DocVec<'_>> = articles
        .iter()
        .filter_map(|art| {
            let meta = find_source(&art.source_id)?;
            let title_toks = tokenize(&art.title);
            if title_toks.len() < 2 {
                return None;
            }
            let mut all_toks = title_toks.clone();
            all_toks.extend(tokenize(&art.snippet));
            Some(DocVec {
                article: art,
                meta,
                title_toks,
                all_toks,
            })
        })
        .collect();

    // Sort newest first so clusters anchor cleanly on recent headlines
    prepared.sort_by(|a, b| b.article.published_ts.cmp(&a.article.published_ts));

    // Compute IDF weights across batch
    let n_docs = (prepared.len() as f64).max(1.0);
    let mut df: HashMap<String, usize> = HashMap::new();
    for d in &prepared {
        for t in &d.all_toks {
            *df.entry(t.clone()).or_insert(0) += 1;
        }
    }
    let idf = |tok: &str| -> f64 {
        let count = df.get(tok).copied().unwrap_or(1) as f64;
        ((n_docs + 1.0) / (count + 1.0)).ln() + 1.0
    };

    let mut drafts: Vec<DraftCluster<'_>> = Vec::new();
    for doc in prepared {
        let mut best_idx: Option<usize> = None;
        let mut best_score = 0.0f64;

        for (ci, cl) in drafts.iter().enumerate() {
            if (cl.latest_ts - doc.article.published_ts).abs() > CLUSTER_WINDOW_SECS {
                continue;
            }
            if cl.docs.iter().any(|existing| existing.meta.id == doc.meta.id) {
                continue;
            }
            let shared_title = doc
                .title_toks
                .iter()
                .filter(|t| cl.merged_title_toks.contains(*t))
                .count();
            if shared_title < 2 {
                continue;
            }

            let union_len = doc
                .title_toks
                .len()
                .saturating_add(cl.merged_title_toks.len())
                .saturating_sub(shared_title);
            let title_jaccard = if union_len > 0 {
                shared_title as f64 / union_len as f64
            } else {
                0.0
            };

            let mut dot = 0.0f64;
            let mut norm_a = 0.0f64;
            let mut norm_b = 0.0f64;
            for t in &doc.title_toks {
                let w = idf(t);
                norm_a += w * w;
                if cl.merged_title_toks.contains(t) {
                    dot += w * w;
                }
            }
            for t in &cl.merged_title_toks {
                let w = idf(t);
                norm_b += w * w;
            }
            let cosine = if norm_a > 0.0 && norm_b > 0.0 {
                dot / (norm_a.sqrt() * norm_b.sqrt())
            } else {
                0.0
            };

            if cosine >= 0.28 || (title_jaccard >= 0.25 && shared_title >= 2) {
                let score = cosine.max(title_jaccard);
                if score > best_score {
                    best_score = score;
                    best_idx = Some(ci);
                }
            }
        }

        if let Some(ci) = best_idx {
            let cl = &mut drafts[ci];
            cl.merged_title_toks.extend(doc.title_toks.iter().cloned());
            if doc.article.published_ts > cl.latest_ts {
                cl.latest_ts = doc.article.published_ts;
            }
            cl.docs.push(doc);
        } else {
            let latest_ts = doc.article.published_ts;
            let merged_title_toks = doc.title_toks.clone();
            drafts.push(DraftCluster {
                docs: vec![doc],
                merged_title_toks,
                latest_ts,
            });
        }
    }

    let mut stories: Vec<StoryCluster> = drafts
        .into_iter()
        .enumerate()
        .map(|(i, draft)| finalize_cluster(i, draft))
        .collect();

    // Rank multi-source stories prominently at the top, breaking ties by recency
    let now = now_epoch_secs();
    stories.sort_by(|a, b| {
        let a_multi = a.articles.len() > 1;
        let b_multi = b.articles.len() > 1;
        b_multi
            .cmp(&a_multi)
            .then_with(|| {
                let sa = story_rank_score(a, now);
                let sb = story_rank_score(b, now);
                sb.partial_cmp(&sa).unwrap_or(std::cmp::Ordering::Equal)
            })
            .then_with(|| b.latest_ts.cmp(&a.latest_ts))
    });
    stories.truncate(MAX_FRONT_STORIES);
    stories
}

fn story_rank_score(st: &StoryCluster, now: i64) -> f64 {
    let age_hours = ((now - st.latest_ts).max(0) as f64) / 3600.0;
    let recency_bonus = 1.0 / (1.0 + age_hours / 8.0);
    (st.articles.len() as f64) * 2.5 + recency_bonus * 3.0
}

fn finalize_cluster(idx: usize, draft: DraftCluster<'_>) -> StoryCluster {
    let mut articles: Vec<SourceCoverage> = draft
        .docs
        .iter()
        .map(|d| SourceCoverage {
            source_id: d.meta.id.to_string(),
            source_name: d.meta.name.to_string(),
            bias: d.meta.bias,
            owner: d.meta.owner.to_string(),
            ownership_kind: d.meta.ownership_kind,
            country: d.meta.country.to_string(),
            headline: d.article.title.clone(),
            snippet: d.article.snippet.clone(),
            url: d.article.url.clone(),
            published_ts: d.article.published_ts,
        })
        .collect();

    // Sort coverage left -> right across political spectrum, then newest
    articles.sort_by(|a, b| {
        a.bias
            .exact_index()
            .cmp(&b.bias.exact_index())
            .then_with(|| b.published_ts.cmp(&a.published_ts))
    });

    // Prefer a Center source headline for neutral front-page framing when available
    let lead = articles
        .iter()
        .find(|a| a.bias == BiasRating::Center)
        .or_else(|| {
            articles
                .iter()
                .find(|a| matches!(a.bias, BiasRating::LeanLeft | BiasRating::LeanRight))
        })
        .unwrap_or(&articles[0]);
    let headline = lead.headline.clone();
    let summary = articles
        .iter()
        .find(|a| !a.snippet.is_empty())
        .map(|a| a.snippet.clone())
        .unwrap_or_default();

    let mut bias_counts = [0usize; 5];
    for a in &articles {
        bias_counts[a.bias.exact_index()] += 1;
    }

    let total = articles.len();
    let left_side = bias_counts[0] + bias_counts[1];
    let center_side = bias_counts[2];
    let right_side = bias_counts[3] + bias_counts[4];

    let bucket_pcts = compute_three_pcts(left_side, center_side, right_side);

    let blindspot = if total < 2 {
        BlindspotKind::None
    } else if right_side >= 2 && (left_side == 0 || (left_side as f64 / total as f64) <= 0.15) {
        BlindspotKind::LeftBlindspot
    } else if left_side >= 2 && (right_side == 0 || (right_side as f64 / total as f64) <= 0.15) {
        BlindspotKind::RightBlindspot
    } else if left_side >= 1 && right_side >= 1 {
        BlindspotKind::Balanced
    } else {
        BlindspotKind::None
    };

    let mut own_map: BTreeMap<OwnershipKind, Vec<String>> = BTreeMap::new();
    let mut parent_counts: HashMap<String, usize> = HashMap::new();
    for a in &articles {
        own_map
            .entry(a.ownership_kind)
            .or_default()
            .push(a.source_name.clone());
        let parent_key = a
            .owner
            .split('/')
            .next()
            .unwrap_or(&a.owner)
            .trim()
            .to_string();
        *parent_counts.entry(parent_key).or_insert(0) += 1;
    }

    let ownership_summary: Vec<OwnershipBucket> = own_map
        .into_iter()
        .map(|(kind, outlets)| OwnershipBucket {
            kind,
            count: outlets.len(),
            outlets,
        })
        .collect();

    let owner_concentration_note = parent_counts
        .into_iter()
        .filter(|(_, cnt)| *cnt >= 2)
        .max_by_key(|(_, cnt)| *cnt)
        .map(|(parent, cnt)| format!("{cnt} outlets in this story share parent owner: {parent}"));

    StoryCluster {
        id: format!("story_{}_{}", draft.latest_ts, idx),
        headline,
        summary,
        latest_ts: draft.latest_ts,
        articles,
        bias_counts,
        bucket_pcts,
        blindspot,
        ownership_summary,
        owner_concentration_note,
    }
}

fn compute_three_pcts(l: usize, c: usize, r: usize) -> [u8; 3] {
    let total = (l + c + r).max(1) as f64;
    let mut pl = ((l as f64 / total) * 100.0).round() as i32;
    let mut pc = ((c as f64 / total) * 100.0).round() as i32;
    let mut pr = ((r as f64 / total) * 100.0).round() as i32;
    let diff = 100 - (pl + pc + pr);
    if diff != 0 {
        if pc >= pl && pc >= pr {
            pc = (pc + diff).clamp(0, 100);
        } else if pl >= pr {
            pl = (pl + diff).clamp(0, 100);
        } else {
            pr = (pr + diff).clamp(0, 100);
        }
    }
    [pl as u8, pc as u8, pr as u8]
}

pub fn format_relative_age(ts: i64, now: i64) -> String {
    let diff = (now - ts).max(0);
    if diff < 90 {
        "now".to_string()
    } else if diff < 3600 {
        format!("{}m", diff / 60)
    } else if diff < 86400 {
        format!("{}h", diff / 3600)
    } else {
        format!("{}d", diff / 86400)
    }
}

pub fn get_cache_dir() -> PathBuf {
    if let Ok(over) = env::var("PINENEWS_CACHE_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_CACHE_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinenews");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".cache").join("pinenews")
}

pub fn load_cached_feed() -> Option<CachedFeedState> {
    let path = get_cache_dir().join("feed_cache.json");
    let raw = fs::read_to_string(path).ok()?;
    serde_json::from_str(&raw).ok()
}

pub fn save_cached_feed(state: &CachedFeedState) -> std::io::Result<()> {
    let dir = get_cache_dir();
    fs::create_dir_all(&dir)?;
    let path = dir.join("feed_cache.json");
    let tmp = dir.join(format!("feed_cache.{}.tmp", std::process::id()));
    let json = serde_json::to_string(state)?;
    fs::write(&tmp, json)?;
    fs::rename(&tmp, &path)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::feed::build_fixture_articles;

    #[test]
    fn clusters_stories_and_detects_blindspots_and_ownership() {
        let now = 1_796_250_000;
        let arts = build_fixture_articles(now);
        let stories = build_story_clusters(&arts);

        // Expect 4 clustered stories (3 multi-source + 1 single-source)
        assert_eq!(stories.len(), 4, "Expected 4 stories from fixture, got {}", stories.len());

        let ecb = stories
            .iter()
            .find(|s| s.headline.contains("European Central Bank"))
            .expect("Expected ECB story");
        assert_eq!(ecb.articles.len(), 4);
        assert_eq!(ecb.blindspot, BlindspotKind::Balanced);
        assert!(ecb.headline.contains("European Central Bank cuts interest rates")); // Center BBC headline preferred

        let wind = stories
            .iter()
            .find(|s| s.headline.to_ascii_lowercase().contains("wind"))
            .expect("Expected offshore wind story");
        assert_eq!(wind.articles.len(), 3);
        assert_eq!(wind.blindspot, BlindspotKind::RightBlindspot);

        let border = stories
            .iter()
            .find(|s| s.headline.to_ascii_lowercase().contains("freight rail"))
            .expect("Expected border freight rail story");
        assert_eq!(border.articles.len(), 3);
        assert_eq!(border.blindspot, BlindspotKind::LeftBlindspot);
        assert!(!border.ownership_summary.is_empty());
    }

    #[test]
    fn disk_cache_roundtrip_works() {
        let now = 1_796_250_000;
        let dir = env::temp_dir().join(format!("pinenews_cache_test_{}", std::process::id()));
        env::set_var("PINENEWS_CACHE_DIR", &dir);
        let stories = build_story_clusters(&build_fixture_articles(now));
        let cached = CachedFeedState {
            fetched_ts: now,
            feeds_ok: 12,
            feeds_total: 24,
            stories,
        };
        save_cached_feed(&cached).expect("save cache");
        let loaded = load_cached_feed().expect("load cache");
        assert_eq!(loaded.stories.len(), 4);
        let _ = fs::remove_dir_all(&dir);
        env::remove_var("PINENEWS_CACHE_DIR");
    }
}
