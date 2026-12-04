#include <gtk/gtk.h>
#include <vte/vte.h>
#include <stdint.h>

static GdkRGBA rgba_hex(uint8_t r, uint8_t g, uint8_t b) {
    GdkRGBA c = { r / 255.0f, g / 255.0f, b / 255.0f, 1.0f };
    return c;
}

GtkWidget *pineterm_vte_new(void) {
    GtkWidget *term = vte_terminal_new();
    g_object_ref_sink(term);

    VteTerminal *vt = VTE_TERMINAL(term);
    vte_terminal_set_scrollback_lines(vt, 5000);
    vte_terminal_set_audible_bell(vt, FALSE);
    vte_terminal_set_mouse_autohide(vt, TRUE);
    vte_terminal_set_scroll_on_output(vt, FALSE);
    vte_terminal_set_scroll_on_keystroke(vt, TRUE);

    PangoFontDescription *desc = pango_font_description_from_string("Monospace 10");
    vte_terminal_set_font(vt, desc);
    pango_font_description_free(desc);

    GdkRGBA bg = rgba_hex(15, 23, 42);
    GdkRGBA fg = rgba_hex(226, 232, 240);
    GdkRGBA palette[16] = {
        rgba_hex(15, 23, 42),   rgba_hex(239, 68, 68),   rgba_hex(34, 197, 94),   rgba_hex(234, 179, 8),
        rgba_hex(59, 130, 246), rgba_hex(168, 85, 247),  rgba_hex(20, 184, 166),  rgba_hex(203, 213, 225),
        rgba_hex(71, 85, 105),  rgba_hex(248, 113, 113), rgba_hex(74, 222, 128),  rgba_hex(250, 204, 21),
        rgba_hex(96, 165, 250), rgba_hex(192, 132, 252), rgba_hex(45, 212, 191),  rgba_hex(248, 250, 252),
    };
    vte_terminal_set_colors(vt, &fg, &bg, palette, 16);

    gtk_widget_set_hexpand(term, TRUE);
    gtk_widget_set_vexpand(term, TRUE);
    return term;
}

void pineterm_vte_spawn_shell(GtkWidget *term, const char *cwd) {
    if (!term || !VTE_IS_TERMINAL(term)) {
        return;
    }
    const char *sh = g_getenv("SHELL");
    if (!sh || !*sh) {
        sh = "/bin/bash";
    }
    const char *argv[] = { sh, NULL };
    const char *work_dir = (cwd && *cwd) ? cwd : g_get_home_dir();
    vte_terminal_spawn_async(
        VTE_TERMINAL(term),
        VTE_PTY_DEFAULT,
        work_dir,
        (char **)argv,
        NULL,
        G_SPAWN_DEFAULT,
        NULL,
        NULL,
        NULL,
        -1,
        NULL,
        NULL,
        NULL
    );
}

void pineterm_vte_feed(GtkWidget *term, const char *data, int32_t len) {
    if (!term || !VTE_IS_TERMINAL(term) || !data || len <= 0) {
        return;
    }
    vte_terminal_feed_child(VTE_TERMINAL(term), data, (gssize)len);
}

void pineterm_vte_copy(GtkWidget *term) {
    if (!term || !VTE_IS_TERMINAL(term)) {
        return;
    }
    vte_terminal_copy_clipboard_format(VTE_TERMINAL(term), VTE_FORMAT_TEXT);
}

void pineterm_vte_paste(GtkWidget *term) {
    if (!term || !VTE_IS_TERMINAL(term)) {
        return;
    }
    vte_terminal_paste_clipboard(VTE_TERMINAL(term));
}

void pineterm_vte_set_font_scale(GtkWidget *term, double scale) {
    if (!term || !VTE_IS_TERMINAL(term)) {
        return;
    }
    vte_terminal_set_font_scale(VTE_TERMINAL(term), scale);
}
