//! Safe Rust wrapper around the Poppler/Cairo C shim for zero-copy BGRA rendering.

use std::ffi::{c_char, c_void, CStr, CString};
use std::path::Path;
use std::ptr;

#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct PdfRect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

#[repr(C)]
struct RawOutlineEntry {
    level: i32,
    page_index: i32,
    title: *mut c_char,
}

#[derive(Clone, Debug)]
pub struct OutlineEntry {
    pub level: i32,
    pub page_index: usize,
    pub title: String,
}

#[derive(Debug)]
pub struct RenderedBuffer {
    pub width: i32,
    pub height: i32,
    pub stride: usize,
    pub effective_scale: f64,
    pub bgra: Vec<u8>,
}

#[derive(Debug)]
pub enum OpenPdfError {
    NeedsPassword,
    Failed(String),
}

enum PopplerDocumentOpaque {}

extern "C" {
    fn pinepdf_free_mem(ptr: *mut c_void);
    fn pinepdf_doc_open(
        path: *const c_char,
        password: *const c_char,
        out_need_password: *mut i32,
        out_err: *mut *mut c_char,
    ) -> *mut PopplerDocumentOpaque;
    fn pinepdf_doc_free(doc: *mut PopplerDocumentOpaque);
    fn pinepdf_doc_n_pages(doc: *mut PopplerDocumentOpaque) -> i32;
    fn pinepdf_doc_title(doc: *mut PopplerDocumentOpaque) -> *mut c_char;
    fn pinepdf_doc_author(doc: *mut PopplerDocumentOpaque) -> *mut c_char;
    fn pinepdf_page_size(
        doc: *mut PopplerDocumentOpaque,
        page_index: i32,
        out_w: *mut f64,
        out_h: *mut f64,
    ) -> i32;
    fn pinepdf_page_render_bgra(
        doc: *mut PopplerDocumentOpaque,
        page_index: i32,
        scale: f64,
        rotation_deg: i32,
        night_mode: i32,
        out_w: *mut i32,
        out_h: *mut i32,
        out_stride: *mut i32,
        out_effective_scale: *mut f64,
    ) -> *mut u8;
    fn pinepdf_page_find_text(
        doc: *mut PopplerDocumentOpaque,
        page_index: i32,
        query: *const c_char,
        out_count: *mut i32,
    ) -> *mut PdfRect;
    fn pinepdf_doc_outline(
        doc: *mut PopplerDocumentOpaque,
        out_count: *mut i32,
    ) -> *mut RawOutlineEntry;
    fn pinepdf_free_outline(entries: *mut RawOutlineEntry, count: i32);
    fn pinepdf_generate_sample_pdf(path: *const c_char) -> i32;
}

/// Owned handle to a Poppler PDF document (confined to the background worker thread or tests).
pub struct PdfDocument {
    raw: *mut PopplerDocumentOpaque,
}

impl Drop for PdfDocument {
    fn drop(&mut self) {
        if !self.raw.is_null() {
            unsafe { pinepdf_doc_free(self.raw) };
            self.raw = ptr::null_mut();
        }
    }
}

unsafe fn take_g_string(ptr: *mut c_char) -> Option<String> {
    if ptr.is_null() {
        return None;
    }
    let s = CStr::from_ptr(ptr).to_string_lossy().trim().to_string();
    pinepdf_free_mem(ptr.cast());
    if s.is_empty() {
        None
    } else {
        Some(s)
    }
}

impl PdfDocument {
    pub fn open(path: &Path, password: Option<&str>) -> Result<Self, OpenPdfError> {
        let c_path = CString::new(path.to_string_lossy().as_bytes())
            .map_err(|_| OpenPdfError::Failed("Path contains NUL byte".to_string()))?;
        let c_pw = match password {
            Some(pw) => Some(
                CString::new(pw.as_bytes())
                    .map_err(|_| OpenPdfError::Failed("Password contains NUL byte".to_string()))?,
            ),
            None => None,
        };

        let mut need_pw: i32 = 0;
        let mut err_ptr: *mut c_char = ptr::null_mut();
        let raw = unsafe {
            pinepdf_doc_open(
                c_path.as_ptr(),
                c_pw.as_ref().map_or(ptr::null(), |p| p.as_ptr()),
                &mut need_pw,
                &mut err_ptr,
            )
        };
        let err_msg = unsafe { take_g_string(err_ptr) };
        if raw.is_null() {
            if need_pw != 0 {
                return Err(OpenPdfError::NeedsPassword);
            }
            return Err(OpenPdfError::Failed(
                err_msg.unwrap_or_else(|| "Unable to open PDF".to_string()),
            ));
        }
        Ok(Self { raw })
    }

    pub fn page_count(&self) -> usize {
        unsafe { pinepdf_doc_n_pages(self.raw).max(0) as usize }
    }

    pub fn title(&self) -> Option<String> {
        unsafe { take_g_string(pinepdf_doc_title(self.raw)) }
    }

    pub fn author(&self) -> Option<String> {
        unsafe { take_g_string(pinepdf_doc_author(self.raw)) }
    }

    pub fn page_size(&self, page_index: usize) -> Option<(f64, f64)> {
        let mut w = 0.0;
        let mut h = 0.0;
        let ok = unsafe { pinepdf_page_size(self.raw, page_index as i32, &mut w, &mut h) };
        if ok != 0 && w > 0.0 && h > 0.0 {
            Some((w, h))
        } else {
            None
        }
    }

    pub fn render_bgra(
        &self,
        page_index: usize,
        scale: f64,
        rotation_deg: i32,
        night_mode: bool,
    ) -> Option<RenderedBuffer> {
        let mut w = 0i32;
        let mut h = 0i32;
        let mut stride = 0i32;
        let mut eff_scale = scale;
        let buf_ptr = unsafe {
            pinepdf_page_render_bgra(
                self.raw,
                page_index as i32,
                scale,
                rotation_deg,
                i32::from(night_mode),
                &mut w,
                &mut h,
                &mut stride,
                &mut eff_scale,
            )
        };
        if buf_ptr.is_null() || w <= 0 || h <= 0 || stride <= 0 {
            return None;
        }
        let byte_len = (stride as usize) * (h as usize);
        let bgra = unsafe { std::slice::from_raw_parts(buf_ptr, byte_len).to_vec() };
        unsafe { pinepdf_free_mem(buf_ptr.cast()) };
        Some(RenderedBuffer {
            width: w,
            height: h,
            stride: stride as usize,
            effective_scale: eff_scale,
            bgra,
        })
    }

    pub fn find_text(&self, page_index: usize, query: &str) -> Vec<PdfRect> {
        let Ok(c_query) = CString::new(query) else {
            return Vec::new();
        };
        let mut count = 0i32;
        let ptr =
            unsafe { pinepdf_page_find_text(self.raw, page_index as i32, c_query.as_ptr(), &mut count) };
        if ptr.is_null() || count <= 0 {
            return Vec::new();
        }
        let rects = unsafe { std::slice::from_raw_parts(ptr, count as usize).to_vec() };
        unsafe { pinepdf_free_mem(ptr.cast()) };
        rects
    }

    pub fn outline(&self) -> Vec<OutlineEntry> {
        let mut count = 0i32;
        let ptr = unsafe { pinepdf_doc_outline(self.raw, &mut count) };
        if ptr.is_null() || count <= 0 {
            if !ptr.is_null() {
                unsafe { pinepdf_free_outline(ptr, count) };
            }
            return Vec::new();
        }
        let slice = unsafe { std::slice::from_raw_parts(ptr, count as usize) };
        let entries = slice
            .iter()
            .filter_map(|raw| {
                if raw.page_index < 0 {
                    return None;
                }
                let title = if raw.title.is_null() {
                    "Untitled".to_string()
                } else {
                    unsafe { CStr::from_ptr(raw.title).to_string_lossy().into_owned() }
                };
                Some(OutlineEntry {
                    level: raw.level,
                    page_index: raw.page_index as usize,
                    title,
                })
            })
            .collect();
        unsafe { pinepdf_free_outline(ptr, count) };
        entries
    }
}

/// Generate a lightweight 3-page searchable PDF using Cairo's PDF surface (used by tests & smoke-test).
pub fn generate_sample_pdf(path: &Path) -> bool {
    let Ok(c_path) = CString::new(path.to_string_lossy().as_bytes()) else {
        return false;
    };
    unsafe { pinepdf_generate_sample_pdf(c_path.as_ptr()) != 0 }
}

/// Transform normalized top-left page coordinates (PDF points) into rotated page pixel coordinates.
pub fn transform_rect_for_rotation(
    rect: PdfRect,
    page_w: f64,
    page_h: f64,
    rotation_deg: i32,
    scale: f64,
) -> (f64, f64, f64, f64) {
    let rot = ((rotation_deg % 360) + 360) % 360;
    let (rx, ry, rw, rh) = match rot {
        90 => (
            page_h - (rect.y + rect.h),
            rect.x,
            rect.h,
            rect.w,
        ),
        180 => (
            page_w - (rect.x + rect.w),
            page_h - (rect.y + rect.h),
            rect.w,
            rect.h,
        ),
        270 => (
            rect.y,
            page_w - (rect.x + rect.w),
            rect.h,
            rect.w,
        ),
        _ => (rect.x, rect.y, rect.w, rect.h),
    };
    (rx * scale, ry * scale, rw * scale, rh * scale)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_pdf_path(tag: &str) -> std::path::PathBuf {
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        std::env::temp_dir().join(format!("pinepdf_test_{tag}_{}_{}.pdf", std::process::id(), ts))
    }

    #[test]
    fn sample_pdf_render_search_and_night_mode() {
        let path = temp_pdf_path("render");
        assert!(generate_sample_pdf(&path));

        let doc = PdfDocument::open(&path, None).expect("open sample pdf");
        assert_eq!(doc.page_count(), 3);
        let (pw, ph) = doc.page_size(0).expect("page size");
        assert!((pw - 595.0).abs() < 1.0 && (ph - 842.0).abs() < 1.0);

        let light = doc.render_bgra(0, 1.0, 0, false).expect("light render");
        assert_eq!(light.width, 595);
        assert_eq!(light.height, 842);
        assert_eq!(light.bgra.len(), light.stride * light.height as usize);
        // Corner pixel should be white paper in light mode
        assert_eq!(&light.bgra[0..3], &[255, 255, 255]);

        let dark = doc.render_bgra(0, 1.0, 90, true).expect("night rotated render");
        assert_eq!(dark.width, 842);
        assert_eq!(dark.height, 595);
        // Corner pixel should be dark canvas (#181B22 -> BGRA [34, 27, 24, 255])
        assert!(dark.bgra[0] < 50 && dark.bgra[1] < 50 && dark.bgra[2] < 50);

        let hits = doc.find_text(0, "RK3399");
        assert!(!hits.is_empty(), "Expected RK3399 hit on page 1");
        assert!(hits[0].x >= 40.0 && hits[0].y >= 60.0 && hits[0].y < 200.0);

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn missing_file_returns_error() {
        let res = PdfDocument::open(Path::new("/tmp/definitely_missing_pinepdf_file.pdf"), None);
        assert!(matches!(res, Err(OpenPdfError::Failed(_))));
    }
}
