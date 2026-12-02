//! Dedicated background PDF worker thread with request coalescing, prefetch, and LRU cache.

use crate::pdf::{OpenPdfError, OutlineEntry, PdfDocument, PdfRect};
use gtk4::gdk;
use gtk4::glib;
use std::cell::RefCell;
use std::collections::{HashMap, VecDeque};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc, Arc};
use std::thread;

pub const MAX_CACHED_PAGES: usize = 7;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct RenderKey {
    pub doc_id: u64,
    pub page: usize,
    pub scale_milli: u32,
    pub rotation: i32,
    pub night_mode: bool,
}

impl RenderKey {
    pub fn new(doc_id: u64, page: usize, scale: f64, rotation: i32, night_mode: bool) -> Self {
        Self {
            doc_id,
            page,
            scale_milli: (scale * 1000.0).round().max(1.0) as u32,
            rotation: ((rotation % 360) + 360) % 360,
            night_mode,
        }
    }
}

#[derive(Clone)]
pub struct CachedTexture {
    pub texture: gdk::MemoryTexture,
}

/// Bounded LRU cache storing rendered GPU-ready MemoryTextures on the UI thread.
pub struct PageCache {
    cap: usize,
    map: HashMap<RenderKey, CachedTexture>,
    order: VecDeque<RenderKey>,
}

impl PageCache {
    pub fn new(cap: usize) -> Self {
        Self {
            cap: cap.max(1),
            map: HashMap::new(),
            order: VecDeque::new(),
        }
    }

    pub fn get(&mut self, key: &RenderKey) -> Option<CachedTexture> {
        let hit = self.map.get(key).cloned()?;
        self.touch(key);
        Some(hit)
    }

    pub fn insert(&mut self, key: RenderKey, val: CachedTexture) {
        if self.map.contains_key(&key) {
            self.map.insert(key, val);
            self.touch(&key);
            return;
        }
        while self.order.len() >= self.cap {
            if let Some(evicted) = self.order.pop_front() {
                self.map.remove(&evicted);
            }
        }
        self.map.insert(key, val);
        self.order.push_back(key);
    }

    pub fn clear(&mut self) {
        self.map.clear();
        self.order.clear();
    }

    pub fn len(&self) -> usize {
        self.map.len()
    }

    fn touch(&mut self, key: &RenderKey) {
        self.order.retain(|k| k != key);
        self.order.push_back(*key);
    }
}

#[derive(Clone, Debug)]
pub struct SearchHit {
    pub page: usize,
    pub rects: Vec<PdfRect>,
}

pub struct DocumentMeta {
    pub doc_id: u64,
    pub path: PathBuf,
    pub title: String,
    pub author: String,
    pub page_count: usize,
    pub page_sizes: Vec<(f64, f64)>,
    pub outline: Vec<OutlineEntry>,
}

pub struct RenderedPageData {
    pub key: RenderKey,
    pub gen: u64,
    pub is_prefetch: bool,
    pub width: i32,
    pub height: i32,
    pub stride: usize,
    pub bgra: Vec<u8>,
}

pub enum WorkerEvent {
    Opened(Result<DocumentMeta, (PathBuf, OpenPdfError)>),
    Rendered(RenderedPageData),
    SearchDone {
        doc_id: u64,
        search_gen: u64,
        query: String,
        hits: Vec<SearchHit>,
    },
}

enum WorkerCmd {
    Open {
        doc_id: u64,
        path: PathBuf,
        password: Option<String>,
    },
    Render {
        doc_id: u64,
        page: usize,
        scale: f64,
        rotation: i32,
        night_mode: bool,
        gen: u64,
    },
    Search {
        doc_id: u64,
        search_gen: u64,
        query: String,
    },
    Shutdown,
}

type EventHandler = Box<dyn FnMut(WorkerEvent) + 'static>;

thread_local! {
    static DISPATCHER: RefCell<Option<EventHandler>> = const { RefCell::new(None) };
}

pub fn set_worker_event_handler(handler: impl FnMut(WorkerEvent) + 'static) {
    DISPATCHER.with(|slot| {
        *slot.borrow_mut() = Some(Box::new(handler));
    });
}

pub fn clear_worker_event_handler() {
    DISPATCHER.with(|slot| {
        *slot.borrow_mut() = None;
    });
}

fn dispatch_to_ui(ev: WorkerEvent) {
    glib::MainContext::default().invoke(move || {
        DISPATCHER.with(|slot| {
            if let Some(ref mut cb) = *slot.borrow_mut() {
                cb(ev);
            }
        });
    });
}

pub struct RenderWorker {
    tx: mpsc::Sender<WorkerCmd>,
    latest_render_gen: Arc<AtomicU64>,
    latest_search_gen: Arc<AtomicU64>,
    next_doc_id: u64,
    join_handle: Option<thread::JoinHandle<()>>,
}

impl RenderWorker {
    pub fn spawn() -> Self {
        let (tx, rx) = mpsc::channel::<WorkerCmd>();
        let render_gen = Arc::new(AtomicU64::new(0));
        let search_gen = Arc::new(AtomicU64::new(0));

        let rgen_bg = render_gen.clone();
        let sgen_bg = search_gen.clone();
        let join_handle = thread::Builder::new()
            .name("pinepdf-worker".to_string())
            .spawn(move || worker_loop(rx, rgen_bg, sgen_bg))
            .expect("spawn pinepdf worker thread");

        Self {
            tx,
            latest_render_gen: render_gen,
            latest_search_gen: search_gen,
            next_doc_id: 1,
            join_handle: Some(join_handle),
        }
    }

    pub fn open_document(&mut self, path: PathBuf, password: Option<String>) -> u64 {
        let doc_id = self.next_doc_id;
        self.next_doc_id += 1;
        // Invalidate pending renders/searches for previous document
        self.latest_render_gen.fetch_add(1, Ordering::SeqCst);
        self.latest_search_gen.fetch_add(1, Ordering::SeqCst);
        let _ = self.tx.send(WorkerCmd::Open {
            doc_id,
            path,
            password,
        });
        doc_id
    }

    pub fn request_render(
        &self,
        doc_id: u64,
        page: usize,
        scale: f64,
        rotation: i32,
        night_mode: bool,
    ) -> u64 {
        let gen = self.latest_render_gen.fetch_add(1, Ordering::SeqCst) + 1;
        let _ = self.tx.send(WorkerCmd::Render {
            doc_id,
            page,
            scale,
            rotation,
            night_mode,
            gen,
        });
        gen
    }

    pub fn request_search(&self, doc_id: u64, query: String) -> u64 {
        let search_gen = self.latest_search_gen.fetch_add(1, Ordering::SeqCst) + 1;
        let _ = self.tx.send(WorkerCmd::Search {
            doc_id,
            search_gen,
            query,
        });
        search_gen
    }

    pub fn shutdown(&mut self) {
        self.latest_render_gen.fetch_add(1, Ordering::SeqCst);
        self.latest_search_gen.fetch_add(1, Ordering::SeqCst);
        let _ = self.tx.send(WorkerCmd::Shutdown);
        if let Some(jh) = self.join_handle.take() {
            let _ = jh.join();
        }
    }
}

fn worker_loop(
    rx: mpsc::Receiver<WorkerCmd>,
    latest_render_gen: Arc<AtomicU64>,
    latest_search_gen: Arc<AtomicU64>,
) {
    let mut current_doc: Option<(u64, PdfDocument)> = None;

    while let Ok(first) = rx.recv() {
        let mut batch = vec![first];
        while let Ok(more) = rx.try_recv() {
            batch.push(more);
        }

        // Coalesce queued commands: keep the latest Open, latest Render, latest Search, or exit on Shutdown.
        let mut latest_open: Option<(u64, PathBuf, Option<String>)> = None;
        let mut latest_render: Option<(u64, usize, f64, i32, bool, u64)> = None;
        let mut latest_search: Option<(u64, u64, String)> = None;
        let mut should_exit = false;

        for cmd in batch {
            match cmd {
                WorkerCmd::Shutdown => {
                    should_exit = true;
                    break;
                }
                WorkerCmd::Open {
                    doc_id,
                    path,
                    password,
                } => {
                    latest_open = Some((doc_id, path, password));
                    latest_render = None;
                    latest_search = None;
                }
                WorkerCmd::Render {
                    doc_id,
                    page,
                    scale,
                    rotation,
                    night_mode,
                    gen,
                } => {
                    latest_render = Some((doc_id, page, scale, rotation, night_mode, gen));
                }
                WorkerCmd::Search {
                    doc_id,
                    search_gen,
                    query,
                } => {
                    latest_search = Some((doc_id, search_gen, query));
                }
            }
        }

        if should_exit {
            break;
        }

        if let Some((doc_id, path, password)) = latest_open {
            match PdfDocument::open(&path, password.as_deref()) {
                Ok(doc) => {
                    let count = doc.page_count();
                    let mut sizes = Vec::with_capacity(count);
                    for i in 0..count {
                        sizes.push(doc.page_size(i).unwrap_or((595.0, 842.0)));
                    }
                    let fallback_title = path
                        .file_name()
                        .map(|n| n.to_string_lossy().into_owned())
                        .unwrap_or_else(|| "Document".to_string());
                    let title = doc.title().unwrap_or(fallback_title);
                    let author = doc.author().unwrap_or_default();
                    let outline = doc.outline();
                    current_doc = Some((doc_id, doc));
                    dispatch_to_ui(WorkerEvent::Opened(Ok(DocumentMeta {
                        doc_id,
                        path,
                        title,
                        author,
                        page_count: count,
                        page_sizes: sizes,
                        outline,
                    })));
                }
                Err(err) => {
                    dispatch_to_ui(WorkerEvent::Opened(Err((path, err))));
                }
            }
        }

        if let Some((doc_id, page, scale, rotation, night_mode, gen)) = latest_render {
            if latest_render_gen.load(Ordering::SeqCst) == gen {
                if let Some((active_id, ref doc)) = current_doc {
                    if active_id == doc_id {
                        if let Some(buf) = doc.render_bgra(page, scale, rotation, night_mode) {
                            let key = RenderKey::new(doc_id, page, scale, rotation, night_mode);
                            dispatch_to_ui(WorkerEvent::Rendered(RenderedPageData {
                                key,
                                gen,
                                is_prefetch: false,
                                width: buf.width,
                                height: buf.height,
                                stride: buf.stride,
                                bgra: buf.bgra,
                            }));
                        }

                        // Opportunistic adjacent-page prefetch (+1, then -1) if no newer UI command arrived
                        let n_pages = doc.page_count();
                        let neighbors: [Option<usize>; 2] = [
                            (page + 1 < n_pages).then_some(page + 1),
                            page.checked_sub(1),
                        ];
                        for neighbor in neighbors.into_iter().flatten() {
                            if latest_render_gen.load(Ordering::SeqCst) != gen {
                                break;
                            }
                            if let Some(buf) = doc.render_bgra(neighbor, scale, rotation, night_mode)
                            {
                                if latest_render_gen.load(Ordering::SeqCst) != gen {
                                    break;
                                }
                                let key =
                                    RenderKey::new(doc_id, neighbor, scale, rotation, night_mode);
                                dispatch_to_ui(WorkerEvent::Rendered(RenderedPageData {
                                    key,
                                    gen,
                                    is_prefetch: true,
                                    width: buf.width,
                                    height: buf.height,
                                    stride: buf.stride,
                                    bgra: buf.bgra,
                                }));
                            }
                        }
                    }
                }
            }
        }

        if let Some((doc_id, search_gen, query)) = latest_search {
            if latest_search_gen.load(Ordering::SeqCst) == search_gen {
                if let Some((active_id, ref doc)) = current_doc {
                    if active_id == doc_id {
                        let count = doc.page_count();
                        let mut hits = Vec::new();
                        for p in 0..count {
                            if latest_search_gen.load(Ordering::SeqCst) != search_gen {
                                break;
                            }
                            let rects = doc.find_text(p, &query);
                            if !rects.is_empty() {
                                hits.push(SearchHit { page: p, rects });
                            }
                        }
                        if latest_search_gen.load(Ordering::SeqCst) == search_gen {
                            dispatch_to_ui(WorkerEvent::SearchDone {
                                doc_id,
                                search_gen,
                                query,
                                hits,
                            });
                        }
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dummy_texture() -> CachedTexture {
        let bytes = glib::Bytes::from_owned(vec![255u8; 4]);
        let tex = gdk::MemoryTexture::new(1, 1, gdk::MemoryFormat::B8g8r8a8Premultiplied, &bytes, 4);
        CachedTexture { texture: tex }
    }

    #[test]
    fn page_cache_evicts_lru_only_when_above_cap() {
        // Test PageCache purely with keys/values? Note gdk::MemoryTexture doesn't need GTK init,
        // so construct directly on any thread.
        let mut cache = PageCache::new(3);
        let k1 = RenderKey::new(1, 0, 1.0, 0, false);
        let k2 = RenderKey::new(1, 1, 1.0, 0, false);
        let k3 = RenderKey::new(1, 2, 1.0, 0, false);
        let k4 = RenderKey::new(1, 3, 1.0, 0, false);

        cache.insert(k1, dummy_texture());
        cache.insert(k2, dummy_texture());
        cache.insert(k3, dummy_texture());
        assert_eq!(cache.len(), 3);
        // Touch k1 so k2 becomes least-recently-used
        assert!(cache.get(&k1).is_some());
        cache.insert(k4, dummy_texture());
        assert_eq!(cache.len(), 3);
        assert!(cache.get(&k2).is_none());
        assert!(cache.get(&k1).is_some());
        assert!(cache.get(&k3).is_some());
        assert!(cache.get(&k4).is_some());
    }
}
