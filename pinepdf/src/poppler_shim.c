#include <poppler.h>
#include <cairo.h>
#include <cairo-pdf.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define PINEPDF_MAX_DIM 2400

typedef struct {
    double x;
    double y;
    double w;
    double h;
} PinePdfRect;

typedef struct {
    int32_t level;
    int32_t page_index;
    char *title;
} PinePdfOutlineEntry;

void pinepdf_free_mem(void *ptr) {
    if (ptr != NULL) {
        g_free(ptr);
    }
}

PopplerDocument *pinepdf_doc_open(
    const char *path,
    const char *password,
    int32_t *out_need_password,
    char **out_err
) {
    if (out_need_password) {
        *out_need_password = 0;
    }
    if (out_err) {
        *out_err = NULL;
    }
    if (!path) {
        if (out_err) {
            *out_err = g_strdup("Missing file path");
        }
        return NULL;
    }

    GError *err = NULL;
    gchar *uri = g_filename_to_uri(path, NULL, &err);
    if (!uri) {
        if (out_err) {
            *out_err = g_strdup(err ? err->message : "Invalid file path");
        }
        g_clear_error(&err);
        return NULL;
    }

    PopplerDocument *doc = poppler_document_new_from_file(uri, password, &err);
    g_free(uri);

    if (!doc) {
        if (err && g_error_matches(err, POPPLER_ERROR, POPPLER_ERROR_ENCRYPTED)) {
            if (out_need_password) {
                *out_need_password = 1;
            }
        }
        if (out_err) {
            *out_err = g_strdup(err ? err->message : "Failed to open PDF");
        }
        g_clear_error(&err);
        return NULL;
    }
    return doc;
}

void pinepdf_doc_free(PopplerDocument *doc) {
    if (doc != NULL) {
        g_object_unref(doc);
    }
}

int32_t pinepdf_doc_n_pages(PopplerDocument *doc) {
    if (!doc) {
        return 0;
    }
    return poppler_document_get_n_pages(doc);
}

char *pinepdf_doc_title(PopplerDocument *doc) {
    if (!doc) {
        return NULL;
    }
    return poppler_document_get_title(doc);
}

char *pinepdf_doc_author(PopplerDocument *doc) {
    if (!doc) {
        return NULL;
    }
    return poppler_document_get_author(doc);
}

int32_t pinepdf_page_size(
    PopplerDocument *doc,
    int32_t page_index,
    double *out_w,
    double *out_h
) {
    if (!doc || page_index < 0 || page_index >= poppler_document_get_n_pages(doc)) {
        return 0;
    }
    PopplerPage *page = poppler_document_get_page(doc, page_index);
    if (!page) {
        return 0;
    }
    double pw = 0.0;
    double ph = 0.0;
    poppler_page_get_size(page, &pw, &ph);
    g_object_unref(page);
    if (out_w) {
        *out_w = pw;
    }
    if (out_h) {
        *out_h = ph;
    }
    return 1;
}

static inline uint8_t clamp_u8(int32_t v) {
    if (v < 0) return 0;
    if (v > 255) return 255;
    return (uint8_t)v;
}

/*
 * Fast smart dark-mode tone mapping on premultiplied CAIRO_FORMAT_ARGB32 (little-endian BGRA).
 * Preserves hue polarity on highlighted diagrams while converting white paper (#FFFFFF) to
 * PinePDF's dark canvas (#181B22) and crisp black ink (#000000) to soft light text (#E6E9EF).
 */
static void apply_night_filter_bgra(uint8_t *buf, size_t n_pixels) {
    for (size_t i = 0; i < n_pixels; ++i) {
        uint8_t *px = buf + (i * 4);
        int32_t b = px[0];
        int32_t g = px[1];
        int32_t r = px[2];
        /* Luminance-preserving inversion mapped cleanly into [#181B22 .. #E6E9EF] */
        int32_t inv_b = 255 - b;
        int32_t inv_g = 255 - g;
        int32_t inv_r = 255 - r;
        px[0] = clamp_u8(34 + (inv_b * 205) / 255);
        px[1] = clamp_u8(27 + (inv_g * 206) / 255);
        px[2] = clamp_u8(24 + (inv_r * 206) / 255);
        px[3] = 255;
    }
}

uint8_t *pinepdf_page_render_bgra(
    PopplerDocument *doc,
    int32_t page_index,
    double scale,
    int32_t rotation_deg,
    int32_t night_mode,
    int32_t *out_w,
    int32_t *out_h,
    int32_t *out_stride,
    double *out_effective_scale
) {
    if (!doc || page_index < 0 || page_index >= poppler_document_get_n_pages(doc)) {
        return NULL;
    }
    PopplerPage *page = poppler_document_get_page(doc, page_index);
    if (!page) {
        return NULL;
    }

    double pw = 0.0;
    double ph = 0.0;
    poppler_page_get_size(page, &pw, &ph);
    if (pw <= 0.0 || ph <= 0.0 || scale <= 0.0) {
        g_object_unref(page);
        return NULL;
    }

    int32_t rot = ((rotation_deg % 360) + 360) % 360;
    double raw_w = (rot == 90 || rot == 270) ? ph * scale : pw * scale;
    double raw_h = (rot == 90 || rot == 270) ? pw * scale : ph * scale;

    double eff_scale = scale;
    double max_side = raw_w > raw_h ? raw_w : raw_h;
    if (max_side > (double)PINEPDF_MAX_DIM) {
        eff_scale = scale * ((double)PINEPDF_MAX_DIM / max_side);
    }

    int32_t img_w = (int32_t)(((rot == 90 || rot == 270) ? ph : pw) * eff_scale + 0.5);
    int32_t img_h = (int32_t)(((rot == 90 || rot == 270) ? pw : ph) * eff_scale + 0.5);
    if (img_w < 1) img_w = 1;
    if (img_h < 1) img_h = 1;

    cairo_surface_t *surf = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, img_w, img_h);
    if (cairo_surface_status(surf) != CAIRO_STATUS_SUCCESS) {
        cairo_surface_destroy(surf);
        g_object_unref(page);
        return NULL;
    }

    cairo_t *cr = cairo_create(surf);
    cairo_set_source_rgb(cr, 1.0, 1.0, 1.0);
    cairo_paint(cr);

    if (rot == 90) {
        cairo_translate(cr, (double)img_w, 0.0);
        cairo_rotate(cr, G_PI / 2.0);
    } else if (rot == 180) {
        cairo_translate(cr, (double)img_w, (double)img_h);
        cairo_rotate(cr, G_PI);
    } else if (rot == 270) {
        cairo_translate(cr, 0.0, (double)img_h);
        cairo_rotate(cr, -G_PI / 2.0);
    }
    cairo_scale(cr, eff_scale, eff_scale);

    poppler_page_render(page, cr);
    cairo_destroy(cr);
    g_object_unref(page);

    cairo_surface_flush(surf);
    int32_t stride = cairo_image_surface_get_stride(surf);
    unsigned char *src = cairo_image_surface_get_data(surf);
    size_t total_bytes = (size_t)stride * (size_t)img_h;
    uint8_t *out_buf = (uint8_t *)g_malloc(total_bytes);
    memcpy(out_buf, src, total_bytes);
    cairo_surface_destroy(surf);

    if (night_mode) {
        if (stride == img_w * 4) {
            apply_night_filter_bgra(out_buf, (size_t)img_w * (size_t)img_h);
        } else {
            for (int32_t y = 0; y < img_h; ++y) {
                apply_night_filter_bgra(out_buf + (size_t)y * (size_t)stride, (size_t)img_w);
            }
        }
    }

    if (out_w) *out_w = img_w;
    if (out_h) *out_h = img_h;
    if (out_stride) *out_stride = stride;
    if (out_effective_scale) *out_effective_scale = eff_scale;
    return out_buf;
}

PinePdfRect *pinepdf_page_find_text(
    PopplerDocument *doc,
    int32_t page_index,
    const char *query,
    int32_t *out_count
) {
    if (out_count) *out_count = 0;
    if (!doc || !query || query[0] == '\0') {
        return NULL;
    }
    if (page_index < 0 || page_index >= poppler_document_get_n_pages(doc)) {
        return NULL;
    }
    PopplerPage *page = poppler_document_get_page(doc, page_index);
    if (!page) {
        return NULL;
    }

    double pw = 0.0;
    double ph = 0.0;
    poppler_page_get_size(page, &pw, &ph);
    GList *matches = poppler_page_find_text_with_options(page, query, POPPLER_FIND_DEFAULT);
    g_object_unref(page);

    guint len = g_list_length(matches);
    if (len == 0) {
        g_list_free(matches);
        return NULL;
    }

    PinePdfRect *rects = (PinePdfRect *)g_malloc(sizeof(PinePdfRect) * len);
    guint i = 0;
    for (GList *l = matches; l != NULL; l = l->next) {
        PopplerRectangle *r = (PopplerRectangle *)l->data;
        rects[i].x = r->x1;
        /* Poppler find_text uses bottom-left origin; convert to top-left origin */
        rects[i].y = ph - r->y2;
        rects[i].w = r->x2 - r->x1;
        rects[i].h = r->y2 - r->y1;
        poppler_rectangle_free(r);
        i++;
    }
    g_list_free(matches);

    if (out_count) {
        *out_count = (int32_t)len;
    }
    return rects;
}

static void collect_outline(
    PopplerDocument *doc,
    PopplerIndexIter *iter,
    int32_t level,
    GArray *arr
) {
    if (!iter) {
        return;
    }
    do {
        PopplerAction *act = poppler_index_iter_get_action(iter);
        if (act) {
            if (act->type == POPPLER_ACTION_GOTO_DEST) {
                PopplerDest *dest = act->goto_dest.dest;
                if (dest && dest->type == POPPLER_DEST_NAMED && dest->named_dest) {
                    dest = poppler_document_find_dest(doc, dest->named_dest);
                } else if (dest) {
                    dest = poppler_dest_copy(dest);
                }
                if (dest && dest->page_num > 0) {
                    PinePdfOutlineEntry entry;
                    entry.level = level;
                    entry.page_index = dest->page_num - 1;
                    entry.title = g_strdup(act->any.title ? act->any.title : "Untitled");
                    g_array_append_val(arr, entry);
                }
                if (dest) {
                    poppler_dest_free(dest);
                }
            }
            poppler_action_free(act);
        }

        PopplerIndexIter *child = poppler_index_iter_get_child(iter);
        if (child) {
            collect_outline(doc, child, level + 1, arr);
            poppler_index_iter_free(child);
        }
    } while (poppler_index_iter_next(iter));
}

PinePdfOutlineEntry *pinepdf_doc_outline(PopplerDocument *doc, int32_t *out_count) {
    if (out_count) *out_count = 0;
    if (!doc) {
        return NULL;
    }
    PopplerIndexIter *iter = poppler_index_iter_new(doc);
    if (!iter) {
        return NULL;
    }

    GArray *arr = g_array_new(FALSE, FALSE, sizeof(PinePdfOutlineEntry));
    collect_outline(doc, iter, 0, arr);
    poppler_index_iter_free(iter);

    *out_count = (int32_t)arr->len;
    return (PinePdfOutlineEntry *)g_array_free(arr, FALSE);
}

void pinepdf_free_outline(PinePdfOutlineEntry *entries, int32_t count) {
    if (!entries) {
        return;
    }
    for (int32_t i = 0; i < count; ++i) {
        g_free(entries[i].title);
    }
    g_free(entries);
}

int32_t pinepdf_generate_sample_pdf(const char *path) {
    if (!path) {
        return 0;
    }
    cairo_surface_t *surf = cairo_pdf_surface_create(path, 595.0, 842.0);
    if (cairo_surface_status(surf) != CAIRO_STATUS_SUCCESS) {
        cairo_surface_destroy(surf);
        return 0;
    }
    cairo_t *cr = cairo_create(surf);
    const char *headings[3] = {
        "PinePDF Benchmark Page 1: RK3399 Hardware",
        "PinePDF Benchmark Page 2: Memory & Cache",
        "PinePDF Benchmark Page 3: Touch Reader"
    };
    const char *bodies[3] = {
        "RK3399 zero-copy BGRA rasterization via Poppler and Cairo.",
        "Bounded 7-page LRU cache and background pre-fetching.",
        "Smooth pinch zoom, rotation, night mode, and fast search."
    };

    for (int i = 0; i < 3; ++i) {
        cairo_set_source_rgb(cr, 1.0, 1.0, 1.0);
        cairo_paint(cr);

        cairo_set_source_rgb(cr, 0.08, 0.08, 0.1);
        cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
        cairo_set_font_size(cr, 20.0);
        cairo_move_to(cr, 48.0, 96.0);
        cairo_show_text(cr, headings[i]);

        cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_NORMAL);
        cairo_set_font_size(cr, 14.0);
        cairo_move_to(cr, 48.0, 140.0);
        cairo_show_text(cr, bodies[i]);

        cairo_show_page(cr);
    }

    cairo_destroy(cr);
    cairo_surface_finish(surf);
    int32_t ok = (cairo_surface_status(surf) == CAIRO_STATUS_SUCCESS) ? 1 : 0;
    cairo_surface_destroy(surf);
    return ok;
}
