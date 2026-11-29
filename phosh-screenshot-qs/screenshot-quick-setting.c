/*
 * Userspace Phosh Quick Setting plugin: "Screenshot"
 * Captures the entire screen via org.gnome.Shell.Screenshot after folding
 * the Phosh top-panel swipe-down drawer.
 */

#include <stddef.h>
#include <stdint.h>

typedef int gint;
typedef unsigned int guint;
typedef unsigned long gulong;
typedef size_t gsize;
typedef gsize GType;
typedef gint gboolean;
typedef char gchar;
typedef void *gpointer;
typedef void (*GCallback)(void);
typedef void (*GClassInitFunc)(gpointer g_class, gpointer class_data);
typedef void (*GInstanceInitFunc)(gpointer instance, gpointer g_class);
typedef void (*GClosureNotify)(gpointer data, gpointer closure);
typedef void (*GAsyncReadyCallback)(gpointer source_object, gpointer res, gpointer user_data);
typedef gboolean (*GSourceFunc)(gpointer user_data);

typedef struct _GTypeInstance {
    gpointer g_class;
} GTypeInstance;

typedef struct _GTypeQuery {
    GType type;
    const gchar *type_name;
    guint class_size;
    guint instance_size;
} GTypeQuery;

typedef struct _GError {
    uint32_t domain;
    gint code;
    gchar *message;
} GError;

#define FALSE 0
#define TRUE 1
#define G_USER_DIRECTORY_PICTURES 4

/* GLib */
extern gchar *g_strdup(const gchar *str);
extern gchar **g_strdupv(gchar **str_array);
extern void g_free(gpointer mem);
extern void g_error_free(GError *error);
extern const gchar *g_get_user_special_dir(gint directory);
extern const gchar *g_get_home_dir(void);
extern gchar *g_build_filename(const gchar *first_element, ...);
extern gchar *g_path_get_basename(const gchar *file_name);
extern gint g_mkdir_with_parents(const gchar *pathname, gint mode);
extern gint g_strcmp0(const gchar *str1, const gchar *str2);
extern guint g_timeout_add(guint interval, GSourceFunc function, gpointer data);
extern gpointer g_date_time_new_now_local(void);
extern gchar *g_date_time_format(gpointer datetime, const gchar *format);
extern void g_date_time_unref(gpointer datetime);
extern gpointer g_variant_new(const gchar *format_string, ...);
extern gpointer g_variant_new_strv(const gchar *const *strv, gint length);
extern gpointer g_variant_parse(gpointer type, const gchar *text, const gchar *limit, const gchar **endptr, GError **error);
extern void g_variant_get(gpointer value, const gchar *format_string, ...);
extern void g_variant_unref(gpointer value);

/* GObject */
extern const gchar *g_intern_static_string(const gchar *string);
extern const gchar *g_type_name(GType type);
extern void g_type_query(GType type, GTypeQuery *query);
extern GType g_type_register_static_simple(
    GType parent_type,
    const gchar *type_name,
    guint class_size,
    GClassInitFunc class_init,
    guint instance_size,
    GInstanceInitFunc instance_init,
    guint flags);
extern void g_object_set(gpointer object, const gchar *first_property_name, ...);
extern void g_object_unref(gpointer object);
extern gulong g_signal_connect_data(
    gpointer instance,
    const gchar *detailed_signal,
    GCallback c_handler,
    gpointer data,
    GClosureNotify destroy_data,
    gint connect_flags);
extern void g_signal_emit_by_name(gpointer instance, const gchar *detailed_signal, ...);
extern gboolean g_type_module_use(gpointer module);

/* GIO */
extern gpointer g_io_extension_point_lookup(const gchar *name);
extern gpointer g_io_extension_point_register(const gchar *name);
extern gpointer g_io_extension_point_implement(
    const gchar *extension_point_name,
    GType type,
    const gchar *extension_name,
    gint priority);
extern gpointer g_bus_get_sync(gint bus_type, gpointer cancellable, GError **error);
extern void g_dbus_connection_call(
    gpointer connection,
    const gchar *bus_name,
    const gchar *object_path,
    const gchar *interface_name,
    const gchar *method_name,
    gpointer parameters,
    gpointer reply_type,
    gint flags,
    gint timeout_msec,
    gpointer cancellable,
    GAsyncReadyCallback callback,
    gpointer user_data);
extern gpointer g_dbus_connection_call_finish(gpointer connection, gpointer res, GError **error);

/* GTK 3 */
extern gpointer gtk_widget_get_parent(gpointer widget);
extern void gtk_widget_show(gpointer widget);

/* libphosh */
extern GType phosh_quick_setting_get_type(void);
extern gpointer phosh_status_icon_new(void);
extern void phosh_status_icon_set_icon_name(gpointer self, const gchar *icon_name);
extern void phosh_status_icon_set_info(gpointer self, const gchar *info);
extern void phosh_status_icon_set_icon_size(gpointer self, gint size);

static gboolean capture_pending = FALSE;

static void send_notification(gpointer conn, const gchar *summary, const gchar *body)
{
    gpointer params;
    gpointer empty_actions;
    gpointer empty_hints;

    if (!conn)
        return;

    /* GVariant format: (susssasa{sv}i) */
    empty_actions = g_variant_new_strv(NULL, 0);
    empty_hints = g_variant_parse(NULL, "@a{sv} {}", NULL, NULL, NULL);
    params = g_variant_new(
        "(susss@as@a{sv}i)",
        "Screenshot",
        (guint)0,
        "screenshot-portrait-symbolic",
        summary,
        body ? body : "",
        empty_actions,
        empty_hints,
        (gint)3500);

    g_dbus_connection_call(
        conn,
        "org.freedesktop.Notifications",
        "/org/freedesktop/Notifications",
        "org.freedesktop.Notifications",
        "Notify",
        params,
        NULL,
        0,
        3000,
        NULL,
        NULL,
        NULL);
}

static void on_screenshot_done(gpointer source_object, gpointer res, gpointer user_data)
{
    GError *err = NULL;
    gpointer reply;
    gchar *requested_path = (gchar *)user_data;

    capture_pending = FALSE;
    reply = g_dbus_connection_call_finish(source_object, res, &err);

    if (!reply) {
        send_notification(
            source_object,
            "Screenshot failed",
            err ? err->message : "Unable to capture screen");
        if (err)
            g_error_free(err);
        g_free(requested_path);
        return;
    }

    gboolean ok = FALSE;
    gchar *used_path = NULL;
    g_variant_get(reply, "(bs)", &ok, &used_path);

    if (ok) {
        const gchar *final_path = (used_path && *used_path) ? used_path : requested_path;
        gchar *base = final_path ? g_path_get_basename(final_path) : g_strdup("Saved to Pictures/Screenshots");
        send_notification(source_object, "Screenshot saved", base);
        g_free(base);
    } else {
        send_notification(source_object, "Screenshot failed", "Screenshot service returned false");
    }

    g_free(used_path);
    g_free(requested_path);
    g_variant_unref(reply);
}

static gchar *build_screenshot_path(void)
{
    const gchar *pics = g_get_user_special_dir(G_USER_DIRECTORY_PICTURES);
    gchar *fallback_pics = NULL;
    gchar *dir;
    gpointer now;
    gchar *tagged;
    gchar *full_path;

    if (!pics || !*pics) {
        fallback_pics = g_build_filename(g_get_home_dir(), "Pictures", NULL);
        pics = fallback_pics;
    }

    dir = g_build_filename(pics, "Screenshots", NULL);
    g_mkdir_with_parents(dir, 0755);

    now = g_date_time_new_now_local();
    tagged = now ? g_date_time_format(now, "Screenshot_%Y%m%d_%H%M%S.png") : g_strdup("Screenshot.png");
    if (now)
        g_date_time_unref(now);

    full_path = g_build_filename(dir, tagged, NULL);
    g_free(tagged);
    g_free(dir);
    g_free(fallback_pics);
    return full_path;
}

static gboolean take_screenshot_timeout(gpointer user_data)
{
    GError *err = NULL;
    gpointer conn;
    gchar *filepath;

    (void)user_data;

    conn = g_bus_get_sync(2 /* G_BUS_TYPE_SESSION */, NULL, &err);
    if (!conn) {
        capture_pending = FALSE;
        if (err)
            g_error_free(err);
        return FALSE;
    }

    filepath = build_screenshot_path();
    g_dbus_connection_call(
        conn,
        "org.gnome.Shell.Screenshot",
        "/org/gnome/Shell/Screenshot",
        "org.gnome.Shell.Screenshot",
        "Screenshot",
        g_variant_new("(bbs)", FALSE, TRUE, filepath),
        NULL,
        0,
        10000,
        NULL,
        on_screenshot_done,
        filepath);

    g_object_unref(conn);
    return FALSE;
}

static void on_clicked(gpointer self, gpointer user_data)
{
    gpointer cur;

    (void)user_data;

    if (capture_pending)
        return;
    capture_pending = TRUE;

    /* Walk up to PhoshSettings ancestor and emit setting-done to fold the drawer cleanly */
    cur = gtk_widget_get_parent(self);
    while (cur != NULL) {
        GType t = ((GTypeInstance *)cur)->g_class ? *(GType *)(((GTypeInstance *)cur)->g_class) : 0;
        const gchar *tname = t ? g_type_name(t) : NULL;
        if (g_strcmp0(tname, "PhoshSettings") == 0) {
            g_signal_emit_by_name(cur, "setting-done");
            break;
        }
        cur = gtk_widget_get_parent(cur);
    }

    /* Delay briefly so Phosh finishes folding the top panel before capturing the screen */
    g_timeout_add(500, take_screenshot_timeout, NULL);
}

static void phosh_screenshot_quick_setting_init(gpointer instance, gpointer g_class)
{
    gpointer icon;

    (void)g_class;

    icon = phosh_status_icon_new();
    phosh_status_icon_set_icon_name(icon, "screenshot-portrait-symbolic");
    phosh_status_icon_set_info(icon, "Screenshot");
    phosh_status_icon_set_icon_size(icon, 1); /* GTK_ICON_SIZE_MENU */
    gtk_widget_show(icon);

    g_object_set(
        instance,
        "status-icon", icon,
        "can-show-status", FALSE,
        NULL);

    g_signal_connect_data(
        instance,
        "clicked",
        (GCallback)on_clicked,
        NULL,
        NULL,
        0);
}

static void phosh_screenshot_quick_setting_class_init(gpointer g_class, gpointer class_data)
{
    (void)g_class;
    (void)class_data;
}

GType phosh_screenshot_quick_setting_get_type(void)
{
    static GType type_id = 0;

    if (!type_id) {
        GType parent = phosh_quick_setting_get_type();
        GTypeQuery q = {0};
        g_type_query(parent, &q);
        type_id = g_type_register_static_simple(
            parent,
            g_intern_static_string("PhoshScreenshotQuickSetting"),
            q.class_size,
            phosh_screenshot_quick_setting_class_init,
            q.instance_size,
            phosh_screenshot_quick_setting_init,
            0);
    }
    return type_id;
}

void g_io_module_load(gpointer module)
{
    g_type_module_use(module);
    if (!g_io_extension_point_lookup("phosh-quick-setting-widget"))
        g_io_extension_point_register("phosh-quick-setting-widget");

    g_io_extension_point_implement(
        "phosh-quick-setting-widget",
        phosh_screenshot_quick_setting_get_type(),
        "screenshot-quick-setting",
        10);
}

void g_io_module_unload(gpointer module)
{
    (void)module;
}

gchar **g_io_module_query(void)
{
    gchar *exts[] = {"phosh-quick-setting-widget", NULL};
    return g_strdupv(exts);
}
