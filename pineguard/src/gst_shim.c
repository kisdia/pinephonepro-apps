#include <gst/gst.h>
#include <gst/app/gstappsink.h>
#include <gst/video/video.h>
#include <stdint.h>
#include <stdlib.h>

typedef void (*PineGuardFrameCb)(
    const uint8_t *bgra,
    int32_t width,
    int32_t height,
    int32_t stride,
    void *user_data
);

typedef struct {
    GstElement *pipeline;
    GstElement *appsink;
    PineGuardFrameCb cb;
    void *user_data;
    volatile gint active;
} PineGuardGstPipeline;

void pineguard_free_str(char *s) {
    if (s != NULL) {
        g_free(s);
    }
}

void pineguard_gst_init(void) {
    static volatile gsize initialized = 0;
    if (g_once_init_enter(&initialized)) {
        gst_init(NULL, NULL);
        g_once_init_leave(&initialized, 1);
    }
}

static GstFlowReturn on_new_sample(GstAppSink *sink, gpointer user_data) {
    PineGuardGstPipeline *pg = (PineGuardGstPipeline *)user_data;
    if (!pg || g_atomic_int_get(&pg->active) == 0) {
        return GST_FLOW_EOS;
    }

    GstSample *sample = gst_app_sink_pull_sample(sink);
    if (!sample) {
        return GST_FLOW_OK;
    }

    if (g_atomic_int_get(&pg->active) == 0) {
        gst_sample_unref(sample);
        return GST_FLOW_EOS;
    }

    GstCaps *caps = gst_sample_get_caps(sample);
    GstBuffer *buf = gst_sample_get_buffer(sample);
    if (caps && buf) {
        GstVideoInfo info;
        if (gst_video_info_from_caps(&info, caps)) {
            GstVideoFrame vframe;
            if (gst_video_frame_map(&vframe, &info, buf, GST_MAP_READ)) {
                const uint8_t *data = (const uint8_t *)GST_VIDEO_FRAME_PLANE_DATA(&vframe, 0);
                int32_t w = (int32_t)GST_VIDEO_FRAME_WIDTH(&vframe);
                int32_t h = (int32_t)GST_VIDEO_FRAME_HEIGHT(&vframe);
                int32_t stride = (int32_t)GST_VIDEO_FRAME_PLANE_STRIDE(&vframe, 0);
                if (pg->cb && data && w > 0 && h > 0 && stride > 0) {
                    pg->cb(data, w, h, stride, pg->user_data);
                }
                gst_video_frame_unmap(&vframe);
            }
        }
    }

    gst_sample_unref(sample);
    return GST_FLOW_OK;
}

PineGuardGstPipeline *pineguard_gst_start(
    const char *pipeline_desc,
    PineGuardFrameCb cb,
    void *user_data,
    char **out_err
) {
    if (out_err) {
        *out_err = NULL;
    }
    pineguard_gst_init();

    GError *err = NULL;
    GstElement *pipe = gst_parse_launch(pipeline_desc, &err);
    if (!pipe) {
        if (out_err) {
            *out_err = g_strdup(err ? err->message : "gst_parse_launch failed");
        }
        g_clear_error(&err);
        return NULL;
    }
    if (err) {
        g_clear_error(&err);
    }

    GstElement *sink = gst_bin_get_by_name(GST_BIN(pipe), "sink");
    if (!sink || !GST_IS_APP_SINK(sink)) {
        if (sink) {
            gst_object_unref(sink);
        }
        gst_element_set_state(pipe, GST_STATE_NULL);
        gst_object_unref(pipe);
        if (out_err) {
            *out_err = g_strdup("Pipeline missing appsink named 'sink'");
        }
        return NULL;
    }

    PineGuardGstPipeline *pg = g_new0(PineGuardGstPipeline, 1);
    pg->pipeline = pipe;
    pg->appsink = sink;
    pg->cb = cb;
    pg->user_data = user_data;
    g_atomic_int_set(&pg->active, 1);

    GstAppSinkCallbacks cbs = {0};
    cbs.new_sample = on_new_sample;
    gst_app_sink_set_callbacks(GST_APP_SINK(sink), &cbs, pg, NULL);

    GstStateChangeReturn ret = gst_element_set_state(pipe, GST_STATE_PLAYING);
    if (ret == GST_STATE_CHANGE_FAILURE) {
        g_atomic_int_set(&pg->active, 0);
        GstAppSinkCallbacks empty_cbs = {0};
        gst_app_sink_set_callbacks(GST_APP_SINK(sink), &empty_cbs, NULL, NULL);
        gst_element_set_state(pipe, GST_STATE_NULL);
        gst_object_unref(sink);
        gst_object_unref(pipe);
        g_free(pg);
        if (out_err) {
            *out_err = g_strdup("Failed to start GStreamer pipeline");
        }
        return NULL;
    }

    return pg;
}

void pineguard_gst_stop(PineGuardGstPipeline *pg, int32_t send_eos) {
    if (!pg) {
        return;
    }
    g_atomic_int_set(&pg->active, 0);
    if (pg->appsink) {
        GstAppSinkCallbacks empty_cbs = {0};
        gst_app_sink_set_callbacks(GST_APP_SINK(pg->appsink), &empty_cbs, NULL, NULL);
    }

    if (pg->pipeline && send_eos) {
        GstBus *bus = gst_element_get_bus(pg->pipeline);
        gst_element_send_event(pg->pipeline, gst_event_new_eos());
        if (bus) {
            GstMessage *msg = gst_bus_timed_pop_filtered(
                bus,
                4 * GST_SECOND,
                (GstMessageType)(GST_MESSAGE_EOS | GST_MESSAGE_ERROR)
            );
            if (msg) {
                gst_message_unref(msg);
            }
            gst_object_unref(bus);
        }
    }

    if (pg->pipeline) {
        gst_element_set_state(pg->pipeline, GST_STATE_NULL);
        gst_object_unref(pg->pipeline);
        pg->pipeline = NULL;
    }
    if (pg->appsink) {
        gst_object_unref(pg->appsink);
        pg->appsink = NULL;
    }
    g_free(pg);
}

int32_t pineguard_gst_capture_jpeg(
    const char *pipeline_desc,
    const char *out_path,
    int32_t skip_frames,
    char **out_err
) {
    if (out_err) {
        *out_err = NULL;
    }
    pineguard_gst_init();

    GError *err = NULL;
    GstElement *pipe = gst_parse_launch(pipeline_desc, &err);
    if (!pipe) {
        if (out_err) {
            *out_err = g_strdup(err ? err->message : "gst_parse_launch failed");
        }
        g_clear_error(&err);
        return 0;
    }
    if (err) {
        g_clear_error(&err);
    }

    GstElement *sink = gst_bin_get_by_name(GST_BIN(pipe), "jsink");
    if (!sink || !GST_IS_APP_SINK(sink)) {
        if (sink) {
            gst_object_unref(sink);
        }
        gst_element_set_state(pipe, GST_STATE_NULL);
        gst_object_unref(pipe);
        if (out_err) {
            *out_err = g_strdup("Timelapse pipeline missing appsink 'jsink'");
        }
        return 0;
    }

    if (gst_element_set_state(pipe, GST_STATE_PLAYING) == GST_STATE_CHANGE_FAILURE) {
        gst_object_unref(sink);
        gst_element_set_state(pipe, GST_STATE_NULL);
        gst_object_unref(pipe);
        if (out_err) {
            *out_err = g_strdup("Failed to start timelapse capture pipeline");
        }
        return 0;
    }

    int32_t total = skip_frames >= 0 ? skip_frames + 1 : 1;
    GstSample *kept = NULL;
    for (int32_t i = 0; i < total; i++) {
        GstSample *s = gst_app_sink_try_pull_sample(GST_APP_SINK(sink), 5 * GST_SECOND);
        if (!s) {
            break;
        }
        if (kept) {
            gst_sample_unref(kept);
        }
        kept = s;
    }

    int32_t ok = 0;
    if (kept) {
        GstBuffer *buf = gst_sample_get_buffer(kept);
        GstMapInfo map;
        if (buf && gst_buffer_map(buf, &map, GST_MAP_READ)) {
            GError *io_err = NULL;
            if (g_file_set_contents(out_path, (const gchar *)map.data, (gssize)map.size, &io_err)) {
                ok = 1;
            } else {
                if (out_err) {
                    *out_err = g_strdup(io_err ? io_err->message : "Failed writing JPEG");
                }
                g_clear_error(&io_err);
            }
            gst_buffer_unmap(buf, &map);
        } else if (out_err) {
            *out_err = g_strdup("Failed mapping JPEG sample buffer");
        }
        gst_sample_unref(kept);
    } else if (out_err) {
        *out_err = g_strdup("Timed out waiting for timelapse camera frame");
    }

    gst_element_set_state(pipe, GST_STATE_NULL);
    gst_object_unref(sink);
    gst_object_unref(pipe);
    return ok;
}
