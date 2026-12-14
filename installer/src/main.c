/* GoonR OS Installer - GTK 3 front end (Linux AppImage and Windows .exe).
 *
 * Linux: runs unprivileged; the actual writing happens in the static
 * goonr-flash-helper started through pkexec (fallback: sudo -A with this
 * program as the askpass dialog).  Windows: the .exe runs elevated and the
 * flashing core runs in a worker thread.
 *
 * Test hooks (never touch real disks):
 *   GOONR_INSTALLER_TEST_TARGET=<image file>   adds the file as a target
 *   GOONR_INSTALLER_AUTORUN=1 + GOONR_TEST_{ISO,USER,PASSWORD,AUTOLOGIN,PERSIST}
 *                                              flashes the test target and exits
 *   GOONR_TEST_ELEVATE=1                       with the above: go through pkexec/sudo
 *                                              (the helper then refuses the image file)
 *   GOONR_INSTALLER_SCREENSHOT=<png>           saves the window and exits
 */
#include <gtk/gtk.h>
#include <glib/gstdio.h>
#include <stdio.h>
#include <string.h>

#include "bdev.h"
#include "crypt_sha512.h"
#include "devices.h"
#include "flashcore.h"

#ifdef G_OS_WIN32
#include <windows.h>
#else
#include <sys/auxv.h>
#include <unistd.h>
#endif

#define APP_TITLE "GoonR OS Installer"

typedef struct {
    GtkWidget *window;
    GtkWidget *iso_button, *iso_status;
    GtkWidget *dev_combo, *dev_refresh, *dev_status;
    GtkWidget *user_entry, *pass_entry, *pass2_entry, *show_pass, *autologin, *kbd_warning;
    GtkWidget *persist;
    GtkWidget *progress, *status, *hint;
    GtkWidget *flash_button, *cancel_button, *quit_button;
    GtkWidget *form;            /* everything that is locked during flashing */

    GPtrArray *devices;         /* GoonrDevice* */
    char      *dev_signature;
    char      *test_target;     /* GOONR_INSTALLER_TEST_TARGET */

    char      *iso_path;
    guint64    iso_bytes;
    gboolean   iso_ok;

    gboolean   busy;
    gboolean   autorun;
    int        exit_code;

    /* current job */
    fc_params  params;
    GString   *pre_ready;       /* helper output before READY (pkexec errors) */
    char      *job_error;
    gboolean   job_ok;
#ifdef G_OS_WIN32
    volatile gint cancel_flag;
#else
    GSubprocess *proc;
    GDataInputStream *proc_out;
    gboolean   proc_ready, proc_eof, proc_exited, tried_sudo;
    char      *helper_copy_dir;
    char      *askpass_path;
#endif
} App;

#ifndef G_OS_WIN32
static void finish_job(App *a);
#endif
static void refresh_devices(App *a, gboolean force);

/* ------------------------------------------------------------------ utils */

static char *human_size(guint64 bytes)
{
    return g_format_size_full(bytes, G_FORMAT_SIZE_DEFAULT);
}

static void set_label(GtkWidget *l, const char *css_class, const char *fmt, ...) G_GNUC_PRINTF(3, 4);
static void set_label(GtkWidget *l, const char *css_class, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    char *s = g_strdup_vprintf(fmt, ap);
    va_end(ap);
    gtk_label_set_text(GTK_LABEL(l), s);
    g_free(s);
    GtkStyleContext *c = gtk_widget_get_style_context(l);
    gtk_style_context_remove_class(c, "ok");
    gtk_style_context_remove_class(c, "bad");
    gtk_style_context_remove_class(c, "warn");
    if (css_class) gtk_style_context_add_class(c, css_class);
}

static void message(App *a, GtkMessageType type, const char *primary, const char *secondary)
{
    if (a->autorun) {
        g_printerr("%s: %s\n", primary, secondary ? secondary : "");
        return;
    }
    GtkWidget *d = gtk_message_dialog_new(GTK_WINDOW(a->window), GTK_DIALOG_MODAL, type, GTK_BUTTONS_CLOSE,
                                          "%s", primary);
    if (secondary) gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(d), "%s", secondary);
    gtk_dialog_run(GTK_DIALOG(d));
    gtk_widget_destroy(d);
}

static const char *reserved_names[] = {
    "root", "bin", "daemon", "mail", "ftp", "http", "nobody", "dbus", "polkitd", "lightdm", "tor", "i2pd",
    "avahi", "colord", "rtkit", "uuidd", "git", "ntp", "geoclue", "usbmux", "named", "dnsmasq", "alpm",
    "adm", "wheel", "users", "video", "audio", "lp", "network", "storage", "power", "log", "optical",
    "scanner", "input", "kvm", "render", "sys", "tty", "disk", "kmem", "utmp", "mem", "uucp", "floppy",
    "games", "locate", "proc", "rfkill", "autologin", "sgx", "nopasswdlogin", "sshd", "systemd-journal",
    "elogind", "seat", "cups", "brlapi", "groups", "nogroup", "smmsp", "saned", "tss", "pipewire", NULL
};

static gboolean name_reserved(const char *u)
{
    for (int i = 0; reserved_names[i]; i++)
        if (!strcmp(u, reserved_names[i])) return TRUE;
    return g_str_has_prefix(u, "systemd-") || g_str_has_prefix(u, "_");
}

/* Characters that sit on different keys of common European layouts (the
 * live desktop uses US): y/z (QWERTZ), a/q/m/w (AZERTY), digits on the
 * AZERTY row, every symbol, and anything non-ASCII. */
static gboolean password_layout_sensitive(const char *p)
{
    for (const unsigned char *c = (const unsigned char *)p; *c; c++) {
        if (*c >= 0x80) return TRUE;
        if (strchr("yzYZaqAQmMwW", *c)) return TRUE;
        if (!g_ascii_isalnum(*c)) return TRUE;
    }
    return FALSE;
}

/* --------------------------------------------------------------- validity */

static GoonrDevice *selected_device(App *a)
{
    int i = gtk_combo_box_get_active(GTK_COMBO_BOX(a->dev_combo));
    if (i < 0 || !a->devices || (guint)i >= a->devices->len) return NULL;
    return a->devices->pdata[i];
}

static gboolean is_test_device(App *a, GoonrDevice *d)
{
    return a->test_target && d && !strcmp(d->path, a->test_target);
}

static void update_state(App *a)
{
    const char *problem = NULL;
    const char *user = gtk_entry_get_text(GTK_ENTRY(a->user_entry));
    const char *p1 = gtk_entry_get_text(GTK_ENTRY(a->pass_entry));
    const char *p2 = gtk_entry_get_text(GTK_ENTRY(a->pass2_entry));
    gboolean persist = gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(a->persist));
    GoonrDevice *d = selected_device(a);

    if (d) {
        guint64 need = a->iso_ok ? fc_min_disk_bytes(a->iso_bytes, persist) : 0;
        char *sz = human_size(d->size);
        if (a->iso_ok && d->size < need) {
            char *nz = human_size(need);
            set_label(a->dev_status, "bad", "%s – too small, needs at least %s%s", sz, nz,
                      persist ? " with persistence" : "");
            g_free(nz);
        } else if (d->where && *d->where) {
            set_label(a->dev_status, "warn", "%s · in use at %s – it will be unmounted and erased", sz, d->where);
        } else {
            set_label(a->dev_status, NULL, "%s · will be completely erased", sz);
        }
        g_free(sz);
    } else {
        set_label(a->dev_status, NULL, "Plug in a USB stick (8 GB or more recommended).");
    }

    gboolean sensitive = password_layout_sensitive(p1);
    gtk_widget_set_visible(a->kbd_warning, *p1 && sensitive);

    if (!a->iso_ok) problem = "Choose a GoonR OS ISO image.";
    else if (!d) problem = "Choose the USB stick to install to.";
    else if (d->size < fc_min_disk_bytes(a->iso_bytes, persist)) problem = "The selected stick is too small.";
    else if (!*user) problem = "Enter a user name.";
    else if (!fc_valid_user(user))
        problem = "User name: lowercase letters, digits, '-' and '_', starting with a letter (max 32).";
    else if (name_reserved(user)) problem = "That user name is reserved by the system; pick another.";
    else if (!*p1) problem = "Enter a password.";
    else if (strcmp(p1, p2) != 0) problem = "The passwords do not match.";

    gtk_label_set_text(GTK_LABEL(a->hint), problem ? problem : "Ready to install.");
    GtkStyleContext *c = gtk_widget_get_style_context(a->hint);
    if (problem) gtk_style_context_remove_class(c, "ok");
    else gtk_style_context_add_class(c, "ok");
    gtk_widget_set_sensitive(a->flash_button, !problem && !a->busy);
}

static void on_changed(GtkWidget *w, App *a)
{
    (void)w;
    update_state(a);
}

static void on_show_pass(GtkToggleButton *b, App *a)
{
    gboolean v = gtk_toggle_button_get_active(b);
    gtk_entry_set_visibility(GTK_ENTRY(a->pass_entry), v);
    gtk_entry_set_visibility(GTK_ENTRY(a->pass2_entry), v);
}

static void set_iso(App *a, const char *path)
{
    char err[512] = "", label[40] = "";
    g_free(a->iso_path);
    a->iso_path = path ? g_strdup(path) : NULL;
    a->iso_ok = FALSE;
    if (!path) {
        set_label(a->iso_status, NULL, "No image chosen. Download the GoonR OS .iso and pick it here.");
    } else if (fc_check_iso(path, &a->iso_bytes, label, sizeof label, err, sizeof err) == 0) {
        char *sz = human_size(a->iso_bytes);
        set_label(a->iso_status, "ok", "✔ %s · %s", label, sz);
        g_free(sz);
        a->iso_ok = TRUE;
    } else {
        set_label(a->iso_status, "bad", "✘ %s", err);
    }
    update_state(a);
}

static void on_iso_set(GtkFileChooserButton *b, App *a)
{
    char *p = gtk_file_chooser_get_filename(GTK_FILE_CHOOSER(b));
    set_iso(a, p);
    g_free(p);
}

/* Newest goonros-*.iso next to the program, in the working dir or Downloads. */
static char *find_default_iso(void)
{
    GPtrArray *dirs = g_ptr_array_new_with_free_func(g_free);
    const char *env;
    if ((env = g_getenv("APPIMAGE"))) g_ptr_array_add(dirs, g_path_get_dirname(env));
    if ((env = g_getenv("GOONR_SFX_DIR"))) g_ptr_array_add(dirs, g_strdup(env));
    g_ptr_array_add(dirs, g_get_current_dir());
    const char *dl = g_get_user_special_dir(G_USER_DIRECTORY_DOWNLOAD);
    if (dl) g_ptr_array_add(dirs, g_strdup(dl));
    g_ptr_array_add(dirs, g_build_filename(g_get_home_dir(), "Downloads", NULL));

    char *best = NULL;
    gint64 best_time = -1;
    for (guint i = 0; i < dirs->len; i++) {
        GDir *dir = g_dir_open(dirs->pdata[i], 0, NULL);
        const char *n;
        while (dir && (n = g_dir_read_name(dir))) {
            char *lower = g_ascii_strdown(n, -1);
            gboolean match = g_str_has_prefix(lower, "goonros") && g_str_has_suffix(lower, ".iso");
            g_free(lower);
            if (!match) continue;
            char *full = g_build_filename(dirs->pdata[i], n, NULL);
            GStatBuf st;
            if (g_stat(full, &st) == 0 && (gint64)st.st_mtime > best_time) {
                best_time = st.st_mtime;
                g_free(best);
                best = full;
            } else {
                g_free(full);
            }
        }
        if (dir) g_dir_close(dir);
    }
    g_ptr_array_unref(dirs);
    return best;
}

/* ---------------------------------------------------------------- devices */

static void refresh_devices(App *a, gboolean force)
{
    if (a->busy) return;
    GPtrArray *devs = goonr_list_devices();
    if (a->test_target) {
        GoonrDevice *t = g_new0(GoonrDevice, 1);
        GStatBuf st;
        t->path = g_strdup(a->test_target);
        t->model = g_strdup("TEST IMAGE FILE");
        t->where = g_strdup("");
        t->size = g_stat(a->test_target, &st) == 0 ? (guint64)st.st_size : 0;
        g_ptr_array_insert(devs, 0, t);
    }
    char *sig = goonr_devices_signature(devs);
    if (!force && a->dev_signature && !strcmp(sig, a->dev_signature)) {
        g_free(sig);
        g_ptr_array_unref(devs);
        return;
    }
    char *prev = NULL;
    GoonrDevice *cur = selected_device(a);
    if (cur) prev = g_strdup(cur->path);

    g_signal_handlers_block_by_func(a->dev_combo, on_changed, a);
    gtk_combo_box_text_remove_all(GTK_COMBO_BOX_TEXT(a->dev_combo));
    int select = -1;
    for (guint i = 0; i < devs->len; i++) {
        GoonrDevice *d = devs->pdata[i];
        char *sz = human_size(d->size);
        char *txt = g_strdup_printf("%s – %s  (%s)", *d->model ? d->model : "USB disk", sz, d->path);
        gtk_combo_box_text_append_text(GTK_COMBO_BOX_TEXT(a->dev_combo), txt);
        g_free(txt);
        g_free(sz);
        if (prev && !strcmp(prev, d->path)) select = (int)i;
    }
    if (select < 0 && devs->len == 1) select = 0;   /* a single stick: preselect it */
    if (a->devices) g_ptr_array_unref(a->devices);
    a->devices = devs;
    gtk_combo_box_set_active(GTK_COMBO_BOX(a->dev_combo), select);
    g_signal_handlers_unblock_by_func(a->dev_combo, on_changed, a);
    g_free(a->dev_signature);
    a->dev_signature = sig;
    g_free(prev);
    update_state(a);
}

static gboolean poll_devices(gpointer ud)
{
    refresh_devices(ud, FALSE);
    return G_SOURCE_CONTINUE;
}

static void on_refresh(GtkButton *b, App *a)
{
    (void)b;
    refresh_devices(a, TRUE);
}

/* -------------------------------------------------------------- progress */

static const char *stage_text(int stage)
{
    switch (stage) {
    case FC_STAGE_PREPARE: return "Preparing";
    case FC_STAGE_WRITE:   return "Writing";
    case FC_STAGE_VERIFY:  return "Verifying";
    case FC_STAGE_FINISH:  return "Finishing";
    default:               return "";
    }
}

static void show_progress(App *a, int stage, guint64 done, guint64 total, const char *msg)
{
    if (msg) gtk_label_set_text(GTK_LABEL(a->status), msg);
    if ((stage == FC_STAGE_WRITE || stage == FC_STAGE_VERIFY) && total) {
        double f = (double)done / (double)total;
        /* Writing is the first 60 %, verifying the remaining 40 %. */
        double all = stage == FC_STAGE_WRITE ? 0.6 * f : 0.6 + 0.4 * f;
        gtk_progress_bar_set_fraction(GTK_PROGRESS_BAR(a->progress), all);
        char *d = human_size(done), *t = human_size(total);
        char *txt = g_strdup_printf("%s %s of %s", stage_text(stage), d, t);
        gtk_progress_bar_set_text(GTK_PROGRESS_BAR(a->progress), txt);
        g_free(txt); g_free(d); g_free(t);
    } else if (stage == FC_STAGE_FINISH) {
        gtk_progress_bar_set_fraction(GTK_PROGRESS_BAR(a->progress), 1.0);
        gtk_progress_bar_set_text(GTK_PROGRESS_BAR(a->progress), "Finishing");
    } else if (stage == FC_STAGE_PREPARE) {
        gtk_progress_bar_set_fraction(GTK_PROGRESS_BAR(a->progress), 0.0);
        gtk_progress_bar_set_text(GTK_PROGRESS_BAR(a->progress), "Preparing");
    }
}

static void set_busy(App *a, gboolean busy)
{
    a->busy = busy;
    gtk_widget_set_sensitive(a->form, !busy);
    gtk_widget_set_visible(a->cancel_button, busy);
    gtk_widget_set_sensitive(a->cancel_button, busy);
    gtk_widget_set_sensitive(a->quit_button, !busy);
    gtk_widget_set_visible(a->progress, TRUE);
    update_state(a);
}

static void job_done_ui(App *a)
{
    set_busy(a, FALSE);
    if (a->job_ok) {
        gtk_progress_bar_set_fraction(GTK_PROGRESS_BAR(a->progress), 1.0);
        gtk_progress_bar_set_text(GTK_PROGRESS_BAR(a->progress), "Done");
        gtk_label_set_text(GTK_LABEL(a->status), "GoonR OS was written and verified.");
        char *sec = g_strdup_printf(
            "The stick was written and verified; you can remove it now.\n\n"
            "Boot from it and log in as \"%s\" with your password.%s",
            a->params.user,
            a->params.persist
                ? "\n\nOn the first boot GoonR OS offers to set up the encrypted persistence partition: "
                  "choose a passphrase there, then reboot. From then on, type that passphrase at startup "
                  "to keep your files (or press Enter for a fresh session)."
                : "");
        message(a, GTK_MESSAGE_INFO, "GoonR OS is ready", sec);
        g_free(sec);
        a->exit_code = 0;
    } else {
        gtk_progress_bar_set_text(GTK_PROGRESS_BAR(a->progress), "Failed");
        gtk_label_set_text(GTK_LABEL(a->status), a->job_error ? a->job_error : "Failed.");
        message(a, GTK_MESSAGE_ERROR, "Installing GoonR OS failed",
                a->job_error ? a->job_error : "Unknown error.");
        a->exit_code = 1;
    }
    memset(a->params.hash, 0, sizeof a->params.hash);
    refresh_devices(a, TRUE);
    if (a->autorun) {
        g_print("AUTORUN %s%s%s\n", a->job_ok ? "OK" : "FAILED", a->job_error ? ": " : "",
                a->job_error ? a->job_error : "");
        gtk_widget_destroy(a->window);
    }
}

/* ----------------------------------------------------- Windows: a thread */
#ifdef G_OS_WIN32

typedef struct { App *a; int stage; guint64 done, total; char *msg; } ProgressMsg;

static gboolean progress_idle(gpointer ud)
{
    ProgressMsg *m = ud;
    show_progress(m->a, m->stage, m->done, m->total, m->msg);
    g_free(m->msg);
    g_free(m);
    return G_SOURCE_REMOVE;
}

static void thread_progress(void *ud, int stage, uint64_t done, uint64_t total, const char *msg)
{
    ProgressMsg *m = g_new0(ProgressMsg, 1);
    m->a = ud; m->stage = stage; m->done = done; m->total = total; m->msg = g_strdup(msg);
    g_idle_add(progress_idle, m);
}

static int thread_cancel(void *ud)
{
    return g_atomic_int_get(&((App *)ud)->cancel_flag);
}

static gboolean thread_done_idle(gpointer ud)
{
    job_done_ui(ud);
    return G_SOURCE_REMOVE;
}

static gpointer flash_thread(gpointer ud)
{
    App *a = ud;
    char err[1024] = "";
    bd_set_source_file(a->params.iso_path);
    a->job_ok = fc_flash(&a->params, thread_progress, thread_cancel, a, err, sizeof err) == 0;
    g_free(a->job_error);
    a->job_error = a->job_ok ? NULL : g_strdup(err);
    g_idle_add(thread_done_idle, a);
    return NULL;
}

static void start_job(App *a)
{
    g_atomic_int_set(&a->cancel_flag, 0);
    g_thread_unref(g_thread_new("flash", flash_thread, a));
}

static void cancel_job(App *a)
{
    g_atomic_int_set(&a->cancel_flag, 1);
}

#else
/* -------------------------------------- Linux: privileged helper process */

static char *self_exe(void)
{
    /* Set by AppRun: under the bundled loader /proc/self/exe is the loader. */
    const char *bin = g_getenv("GOONR_INSTALLER_BIN");
    if (bin && g_file_test(bin, G_FILE_TEST_IS_EXECUTABLE)) return g_strdup(bin);
    return g_file_read_link("/proc/self/exe", NULL);
}

static char *helper_path(App *a, GError **error)
{
    char *exe = self_exe();
    char *dir = exe ? g_path_get_dirname(exe) : g_strdup(".");
    char *helper = g_build_filename(dir, "goonr-flash-helper", NULL);
    g_free(exe);
    g_free(dir);
    if (!g_file_test(helper, G_FILE_TEST_IS_EXECUTABLE)) {
        g_set_error(error, G_IO_ERROR, G_IO_ERROR_NOT_FOUND, "goonr-flash-helper is missing next to the installer");
        g_free(helper);
        return NULL;
    }
    if (!g_getenv("APPIMAGE")) return helper;

    /* root cannot read the AppImage's FUSE mount: copy the static helper out. */
    char *base = g_build_filename(g_get_user_cache_dir(), "goonr-installer", NULL);
    g_mkdir_with_parents(base, 0700);
    char *tmpl = g_build_filename(base, "run-XXXXXX", NULL);
    g_free(base);
    if (!g_mkdtemp_full(tmpl, 0700)) {
        g_set_error(error, G_IO_ERROR, G_IO_ERROR_FAILED, "cannot create %s", tmpl);
        g_free(tmpl);
        g_free(helper);
        return NULL;
    }
    char *copy = g_build_filename(tmpl, "goonr-flash-helper", NULL);
    char *data = NULL;
    gsize len = 0;
    gboolean ok = g_file_get_contents(helper, &data, &len, error) &&
                  g_file_set_contents(copy, data, (gssize)len, error) &&
                  g_chmod(copy, 0700) == 0;
    g_free(data);
    g_free(helper);
    if (!ok) { g_free(copy); g_free(tmpl); return NULL; }
    a->helper_copy_dir = tmpl;
    return copy;
}

static void send_request(App *a)
{
    fc_params *p = &a->params;
    GString *r = g_string_new(NULL);
    g_string_append_printf(r, "iso=%s\ndevice=%s\nexpect_size=%" G_GUINT64_FORMAT "\n", p->iso_path, p->device,
                           (guint64)p->expect_size);
    g_string_append_printf(r, "persist=%d\nautologin=%d\nuser=%s\nhash=%s\nid=%s\ntest_file=%d\ngo\n",
                           p->persist, p->autologin, p->user, p->hash, p->id, p->test_file);
    GOutputStream *in = g_subprocess_get_stdin_pipe(a->proc);
    GError *e = NULL;
    if (!g_output_stream_write_all(in, r->str, r->len, NULL, NULL, &e) || !g_output_stream_flush(in, NULL, &e)) {
        g_free(a->job_error);
        a->job_error = g_strdup_printf("cannot talk to the helper: %s", e->message);
        g_error_free(e);
    }
    memset(r->str, 0, r->len);
    g_string_free(r, TRUE);
}

static void handle_line(App *a, const char *line)
{
    if (!a->proc_ready) {
        if (!strcmp(line, "READY")) {
            a->proc_ready = TRUE;
            send_request(a);
        } else {
            if (a->pre_ready->len < 4000) g_string_append_printf(a->pre_ready, "%s\n", line);
        }
        return;
    }
    if (g_str_has_prefix(line, "P ")) {
        int stage = 0;
        guint64 done = 0, total = 0;
        if (sscanf(line + 2, "%d %" G_GUINT64_FORMAT " %" G_GUINT64_FORMAT, &stage, &done, &total) == 3)
            show_progress(a, stage, done, total, NULL);
    } else if (g_str_has_prefix(line, "M ")) {
        gtk_label_set_text(GTK_LABEL(a->status), line + 2);
    } else if (g_str_has_prefix(line, "ERR ")) {
        g_free(a->job_error);
        a->job_error = g_strdup(line + 4);
    } else if (!strcmp(line, "OK")) {
        a->job_ok = TRUE;
    }
}

static void read_next(App *a);

static void on_line(GObject *src, GAsyncResult *res, gpointer ud)
{
    App *a = ud;
    gsize len = 0;
    char *line = g_data_input_stream_read_line_finish_utf8(G_DATA_INPUT_STREAM(src), res, &len, NULL);
    if (!line) {
        a->proc_eof = TRUE;
        finish_job(a);
        return;
    }
    handle_line(a, line);
    g_free(line);
    read_next(a);
}

static void read_next(App *a)
{
    g_data_input_stream_read_line_async(a->proc_out, G_PRIORITY_DEFAULT, NULL, on_line, a);
}

static void on_proc_exit(GObject *src, GAsyncResult *res, gpointer ud)
{
    App *a = ud;
    g_subprocess_wait_finish(G_SUBPROCESS(src), res, NULL);
    a->proc_exited = TRUE;
    finish_job(a);
}

static gboolean launch(App *a, const char *const *argv, GError **error)
{
    GSubprocessLauncher *l = g_subprocess_launcher_new(G_SUBPROCESS_FLAGS_STDIN_PIPE |
                                                       G_SUBPROCESS_FLAGS_STDOUT_PIPE |
                                                       G_SUBPROCESS_FLAGS_STDERR_MERGE);
    /* AppImage library paths must not leak into pkexec/sudo or the helper. */
    g_subprocess_launcher_unsetenv(l, "LD_LIBRARY_PATH");
    g_subprocess_launcher_unsetenv(l, "LD_PRELOAD");
    if (a->askpass_path) g_subprocess_launcher_setenv(l, "SUDO_ASKPASS", a->askpass_path, TRUE);
    a->proc = g_subprocess_launcher_spawnv(l, argv, error);
    g_object_unref(l);
    if (!a->proc) return FALSE;
    a->proc_ready = a->proc_eof = a->proc_exited = FALSE;
    g_string_truncate(a->pre_ready, 0);
    a->proc_out = g_data_input_stream_new(g_subprocess_get_stdout_pipe(a->proc));
    read_next(a);
    g_subprocess_wait_async(a->proc, NULL, on_proc_exit, a);
    return TRUE;
}

static char *write_askpass(App *a)
{
    /* Not $APPIMAGE: starting that again needs FUSE, which may be missing. */
    const char *apprun = g_getenv("GOONR_INSTALLER_APPRUN");
    char *exe = apprun ? g_strdup(apprun) : self_exe();
    if (!exe) return NULL;
    char *dir = a->helper_copy_dir ? g_strdup(a->helper_copy_dir) : NULL;
    if (!dir) {
        char *base = g_build_filename(g_get_user_cache_dir(), "goonr-installer", NULL);
        g_mkdir_with_parents(base, 0700);
        dir = g_build_filename(base, "run-XXXXXX", NULL);
        g_free(base);
        if (!g_mkdtemp_full(dir, 0700)) { g_free(dir); g_free(exe); return NULL; }
        a->helper_copy_dir = g_strdup(dir);
    }
    char *path = g_build_filename(dir, "askpass", NULL);
    char *q = g_shell_quote(exe);
    char *script = g_strdup_printf("#!/bin/sh\nexec %s --askpass \"$@\"\n", q);
    gboolean ok = g_file_set_contents(path, script, -1, NULL) && g_chmod(path, 0700) == 0;
    g_free(script); g_free(q); g_free(exe); g_free(dir);
    if (!ok) { g_free(path); return NULL; }
    return path;
}

static gboolean have_program(const char *name)
{
    char *p = g_find_program_in_path(name);
    g_free(p);
    return p != NULL;
}

static gboolean have_elevation(void)
{
    return have_program("pkexec") || have_program("sudo");
}

static void start_job(App *a)
{
    GError *e = NULL;
    gboolean direct = (a->params.test_file && !g_getenv("GOONR_TEST_ELEVATE")) || geteuid() == 0;
    a->job_ok = FALSE;
    g_free(a->job_error);
    a->job_error = NULL;
    a->tried_sudo = FALSE;
    if (!direct && !have_elevation()) {
        a->job_error = g_strdup("Neither pkexec nor sudo is installed; nothing was written.\n\n"
                                "Run the installer as root instead, for example with doas.");
        job_done_ui(a);
        return;
    }
    char *helper = helper_path(a, &e);
    if (!helper) {
        a->job_error = g_strdup(e->message);
        g_error_free(e);
        job_done_ui(a);
        return;
    }
    g_object_set_data_full(G_OBJECT(a->window), "helper", helper, g_free);

    gboolean ok;
    if (direct) {
        const char *argv[] = { helper, NULL };
        ok = launch(a, argv, &e);
    } else if (g_find_program_in_path("pkexec")) {
        char *pk = g_find_program_in_path("pkexec");
        const char *argv[] = { pk, helper, NULL };
        ok = launch(a, argv, &e);
        g_free(pk);
    } else {
        a->tried_sudo = TRUE;
        a->askpass_path = write_askpass(a);
        const char *argv[] = { "sudo", "-A", "-k", helper, NULL };
        ok = launch(a, argv, &e);
    }
    if (!ok) {
        a->job_error = g_strdup_printf("cannot start the helper: %s", e->message);
        g_error_free(e);
        job_done_ui(a);
    }
}

static void cleanup_helper(App *a)
{
    if (a->helper_copy_dir) {
        GDir *d = g_dir_open(a->helper_copy_dir, 0, NULL);
        const char *n;
        while (d && (n = g_dir_read_name(d))) {
            char *p = g_build_filename(a->helper_copy_dir, n, NULL);
            g_unlink(p);
            g_free(p);
        }
        if (d) g_dir_close(d);
        g_rmdir(a->helper_copy_dir);
        g_clear_pointer(&a->helper_copy_dir, g_free);
    }
    g_clear_pointer(&a->askpass_path, g_free);
}

static void finish_job(App *a)
{
    if (!a->proc_eof || !a->proc_exited) return;
    int status = g_subprocess_get_if_exited(a->proc) ? g_subprocess_get_exit_status(a->proc) : -1;
    gboolean ready = a->proc_ready;
    g_clear_object(&a->proc_out);
    g_clear_object(&a->proc);

    if (!ready) {
        /* Elevation did not happen.  pkexec: 126 = dialog dismissed,
         * 127 = not authorized / no authentication agent. */
        char *out = g_strstrip(g_strdup(a->pre_ready->str));
        if (status == 126 && !a->tried_sudo) {
            a->job_error = g_strdup("Administrator authorization was cancelled; nothing was written.");
        } else if (!a->tried_sudo && g_find_program_in_path("sudo")) {
            a->tried_sudo = TRUE;
            a->askpass_path = write_askpass(a);
            const char *helper = g_object_get_data(G_OBJECT(a->window), "helper");
            const char *argv[] = { "sudo", "-A", "-k", helper, NULL };
            GError *e = NULL;
            g_free(out);
            if (launch(a, argv, &e)) return;
            a->job_error = g_strdup_printf("cannot start sudo: %s", e->message);
            g_error_free(e);
            out = NULL;
        } else {
            a->job_error = g_strdup_printf("Could not get administrator rights; nothing was written.%s%s\n\n"
                                           "You can also run the installer as root.",
                                           out && *out ? "\n\n" : "", out ? out : "");
        }
        g_free(out);
    } else if (!a->job_ok && !a->job_error) {
        a->job_error = g_strdup_printf("the helper stopped unexpectedly (status %d)", status);
    }
    cleanup_helper(a);
    job_done_ui(a);
}

static void cancel_job(App *a)
{
    if (!a->proc || !a->proc_ready) return;
    GOutputStream *in = g_subprocess_get_stdin_pipe(a->proc);
    g_output_stream_write_all(in, "cancel\n", 7, NULL, NULL, NULL);
    g_output_stream_flush(in, NULL, NULL);
}

/* `installer --askpass PROMPT`: the SUDO_ASKPASS dialog. */
static int run_askpass(int argc, char **argv)
{
    gtk_init(&argc, &argv);
    GtkWidget *d = gtk_dialog_new_with_buttons(APP_TITLE, NULL, GTK_DIALOG_MODAL, "_Cancel", GTK_RESPONSE_CANCEL,
                                               "_OK", GTK_RESPONSE_OK, NULL);
    gtk_dialog_set_default_response(GTK_DIALOG(d), GTK_RESPONSE_OK);
    GtkWidget *box = gtk_dialog_get_content_area(GTK_DIALOG(d));
    gtk_container_set_border_width(GTK_CONTAINER(box), 12);
    gtk_box_set_spacing(GTK_BOX(box), 8);
    GtkWidget *l = gtk_label_new("Enter your password to let the installer write to the USB stick (sudo):");
    gtk_label_set_line_wrap(GTK_LABEL(l), TRUE);
    gtk_label_set_xalign(GTK_LABEL(l), 0);
    GtkWidget *e = gtk_entry_new();
    gtk_entry_set_visibility(GTK_ENTRY(e), FALSE);
    gtk_entry_set_activates_default(GTK_ENTRY(e), TRUE);
    gtk_box_pack_start(GTK_BOX(box), l, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(box), e, FALSE, FALSE, 0);
    gtk_widget_show_all(d);
    int r = gtk_dialog_run(GTK_DIALOG(d));
    if (r == GTK_RESPONSE_OK) {
        g_print("%s\n", gtk_entry_get_text(GTK_ENTRY(e)));
        gtk_entry_set_text(GTK_ENTRY(e), "");
    }
    gtk_widget_destroy(d);
    return r == GTK_RESPONSE_OK ? 0 : 1;
}
#endif

/* ------------------------------------------------------------ flash flow */

static gboolean confirm_erase(App *a, GoonrDevice *d)
{
    if (a->autorun) return TRUE;
    char *sz = human_size(d->size);
    GtkWidget *dlg = gtk_message_dialog_new(GTK_WINDOW(a->window), GTK_DIALOG_MODAL, GTK_MESSAGE_WARNING,
                                            GTK_BUTTONS_NONE, "Erase %s?", *d->model ? d->model : d->path);
    gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(dlg),
        "%s, %s%s%s\n\nEVERYTHING on this stick will be deleted and replaced by GoonR OS. "
        "This cannot be undone.",
        d->path, sz, *d->where ? "\nCurrently mounted at " : "", d->where);
    gtk_dialog_add_button(GTK_DIALOG(dlg), "_Cancel", GTK_RESPONSE_CANCEL);
    GtkWidget *ok = gtk_dialog_add_button(GTK_DIALOG(dlg), "_Erase and install", GTK_RESPONSE_ACCEPT);
    gtk_style_context_add_class(gtk_widget_get_style_context(ok), "destructive-action");
    gtk_dialog_set_default_response(GTK_DIALOG(dlg), GTK_RESPONSE_CANCEL);
    int r = gtk_dialog_run(GTK_DIALOG(dlg));
    gtk_widget_destroy(dlg);
    g_free(sz);
    return r == GTK_RESPONSE_ACCEPT;
}

static void on_flash(GtkButton *b, App *a)
{
    (void)b;
    update_state(a);
    if (!gtk_widget_get_sensitive(a->flash_button) || a->busy) return;
    GoonrDevice *d = selected_device(a);
    if (!d || !a->iso_ok) return;

    /* Re-check the image right before using it. */
    char err[512];
    guint64 bytes;
    if (fc_check_iso(a->iso_path, &bytes, NULL, 0, err, sizeof err) != 0 || bytes != a->iso_bytes) {
        set_iso(a, a->iso_path);
        message(a, GTK_MESSAGE_ERROR, "The ISO image changed or is unreadable", err);
        return;
    }
    if (!confirm_erase(a, d)) return;

    fc_params *p = &a->params;
    memset(p, 0, sizeof *p);
    g_strlcpy(p->iso_path, a->iso_path, sizeof p->iso_path);
    g_strlcpy(p->device, d->path, sizeof p->device);
    p->expect_size = d->size;
    p->test_file = is_test_device(a, d);
    p->persist = gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(a->persist));
    p->autologin = gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(a->autologin));
    g_strlcpy(p->user, gtk_entry_get_text(GTK_ENTRY(a->user_entry)), sizeof p->user);

    char *hash = goonr_sha512_crypt(gtk_entry_get_text(GTK_ENTRY(a->pass_entry)));
    guint8 rnd[16];
    if (!hash || fc_random(rnd, sizeof rnd) != 0) {
        g_free(hash);
        message(a, GTK_MESSAGE_ERROR, "The system random number generator failed", NULL);
        return;
    }
    g_strlcpy(p->hash, hash, sizeof p->hash);
    memset(hash, 0, strlen(hash));
    g_free(hash);
    for (int i = 0; i < 16; i++) g_snprintf(p->id + 2 * i, 3, "%02x", rnd[i]);

    g_free(a->job_error);
    a->job_error = NULL;
    a->job_ok = FALSE;
    set_busy(a, TRUE);
    show_progress(a, FC_STAGE_PREPARE, 0, 0, "Starting…");
    start_job(a);
}

static void on_cancel(GtkButton *b, App *a)
{
    (void)b;
    if (!a->busy) return;
    GtkWidget *dlg = gtk_message_dialog_new(GTK_WINDOW(a->window), GTK_DIALOG_MODAL, GTK_MESSAGE_QUESTION,
                                            GTK_BUTTONS_YES_NO, "Stop installing?");
    gtk_message_dialog_format_secondary_text(GTK_MESSAGE_DIALOG(dlg),
        "The stick will be left empty and unusable until you install again.");
    int r = gtk_dialog_run(GTK_DIALOG(dlg));
    gtk_widget_destroy(dlg);
    if (r == GTK_RESPONSE_YES && a->busy) {
        gtk_widget_set_sensitive(a->cancel_button, FALSE);
        gtk_label_set_text(GTK_LABEL(a->status), "Stopping…");
        cancel_job(a);
    }
}

static gboolean on_delete(GtkWidget *w, GdkEvent *e, App *a)
{
    (void)w; (void)e;
    if (!a->busy) return FALSE;
    message(a, GTK_MESSAGE_WARNING, "Installation in progress",
            "Wait until it finishes, or press Cancel first.");
    return TRUE;
}

static void on_quit(GtkButton *b, App *a)
{
    (void)b;
    if (!a->busy) gtk_widget_destroy(a->window);
}

/* --------------------------------------------------------------- the UI */

static const char *css =
    ".banner { padding: 18px 20px; background: linear-gradient(135deg, #0b1d2c, #13314a); }"
    ".banner .title { color: #ffffff; font-size: 20px; font-weight: 700; }"
    ".banner .subtitle { color: #9cc3df; }"
    ".section { font-weight: 700; margin-top: 6px; }"
    ".dim { opacity: 0.75; font-size: 0.92em; }"
    "label.ok { color: #3fb950; }"
    "label.bad { color: #f85149; }"
    "label.warn { color: #d29922; }"
    ".hint { font-size: 0.92em; }";

static GtkWidget *row_label(const char *text)
{
    GtkWidget *l = gtk_label_new_with_mnemonic(text);
    gtk_label_set_xalign(GTK_LABEL(l), 1.0);
    return l;
}

static GtkWidget *dim_label(const char *text)
{
    GtkWidget *l = gtk_label_new(text);
    gtk_label_set_xalign(GTK_LABEL(l), 0);
    gtk_label_set_line_wrap(GTK_LABEL(l), TRUE);
    gtk_label_set_max_width_chars(GTK_LABEL(l), 60);
    gtk_style_context_add_class(gtk_widget_get_style_context(l), "dim");
    return l;
}

static gboolean screenshot_and_quit(gpointer ud)
{
    App *a = ud;
    GtkWidget *child = gtk_bin_get_child(GTK_BIN(a->window));
    int w = gtk_widget_get_allocated_width(child), h = gtk_widget_get_allocated_height(child);
    cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, w, h);
    cairo_t *cr = cairo_create(s);
    GtkStyleContext *sc = gtk_widget_get_style_context(a->window);
    gtk_render_background(sc, cr, 0, 0, w, h);
    gtk_widget_draw(child, cr);
    cairo_destroy(cr);
    cairo_surface_write_to_png(s, g_getenv("GOONR_INSTALLER_SCREENSHOT"));
    cairo_surface_destroy(s);
    gtk_widget_destroy(a->window);
    return G_SOURCE_REMOVE;
}

static gboolean autorun_start(gpointer ud)
{
    App *a = ud;
    on_flash(NULL, a);
    if (!a->busy) {
        g_print("AUTORUN FAILED: %s\n", gtk_label_get_text(GTK_LABEL(a->hint)));
        a->exit_code = 1;
        gtk_widget_destroy(a->window);
    }
    return G_SOURCE_REMOVE;
}

static void build_ui(GtkApplication *gapp, App *a)
{
    GtkCssProvider *prov = gtk_css_provider_new();
    gtk_css_provider_load_from_data(prov, css, -1, NULL);
    gtk_style_context_add_provider_for_screen(gdk_screen_get_default(), GTK_STYLE_PROVIDER(prov),
                                              GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
    g_object_unref(prov);
    g_object_set(gtk_settings_get_default(), "gtk-application-prefer-dark-theme", TRUE, NULL);

    a->window = gtk_application_window_new(gapp);
    gtk_window_set_title(GTK_WINDOW(a->window), APP_TITLE);
    gtk_window_set_resizable(GTK_WINDOW(a->window), FALSE);
    GdkPixbuf *icon = gdk_pixbuf_new_from_resource("/org/goonr/installer/goonr-installer.png", NULL);
    if (icon) {
        gtk_window_set_icon(GTK_WINDOW(a->window), icon);
    }
    g_signal_connect(a->window, "delete-event", G_CALLBACK(on_delete), a);

    GtkWidget *outer = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
    gtk_container_add(GTK_CONTAINER(a->window), outer);

    /* banner */
    GtkWidget *banner = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 14);
    gtk_style_context_add_class(gtk_widget_get_style_context(banner), "banner");
    if (icon) {
        GdkPixbuf *small = gdk_pixbuf_scale_simple(icon, 56, 56, GDK_INTERP_BILINEAR);
        gtk_box_pack_start(GTK_BOX(banner), gtk_image_new_from_pixbuf(small), FALSE, FALSE, 0);
        g_object_unref(small);
        g_object_unref(icon);
    }
    GtkWidget *titles = gtk_box_new(GTK_ORIENTATION_VERTICAL, 2);
    gtk_widget_set_valign(titles, GTK_ALIGN_CENTER);
    GtkWidget *t1 = gtk_label_new(APP_TITLE);
    gtk_label_set_xalign(GTK_LABEL(t1), 0);
    gtk_style_context_add_class(gtk_widget_get_style_context(t1), "title");
    GtkWidget *t2 = gtk_label_new("Puts GoonR OS on a USB stick, with your own login and encrypted persistence.");
    gtk_label_set_xalign(GTK_LABEL(t2), 0);
    gtk_style_context_add_class(gtk_widget_get_style_context(t2), "subtitle");
    gtk_box_pack_start(GTK_BOX(titles), t1, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(titles), t2, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(banner), titles, TRUE, TRUE, 0);
    gtk_box_pack_start(GTK_BOX(outer), banner, FALSE, FALSE, 0);

    GtkWidget *body = gtk_box_new(GTK_ORIENTATION_VERTICAL, 10);
    gtk_container_set_border_width(GTK_CONTAINER(body), 18);
    gtk_box_pack_start(GTK_BOX(outer), body, TRUE, TRUE, 0);

    GtkWidget *grid = gtk_grid_new();
    a->form = grid;
    gtk_grid_set_row_spacing(GTK_GRID(grid), 6);
    gtk_grid_set_column_spacing(GTK_GRID(grid), 12);
    gtk_box_pack_start(GTK_BOX(body), grid, FALSE, FALSE, 0);
    int row = 0;

    /* ISO */
    GtkWidget *l = row_label("_ISO image");
    a->iso_button = gtk_file_chooser_button_new("Choose the GoonR OS ISO", GTK_FILE_CHOOSER_ACTION_OPEN);
    gtk_label_set_mnemonic_widget(GTK_LABEL(l), a->iso_button);
    GtkFileFilter *f = gtk_file_filter_new();
    gtk_file_filter_set_name(f, "ISO images (*.iso)");
    gtk_file_filter_add_pattern(f, "*.iso");
    gtk_file_filter_add_pattern(f, "*.ISO");
    gtk_file_chooser_add_filter(GTK_FILE_CHOOSER(a->iso_button), f);
    gtk_widget_set_hexpand(a->iso_button, TRUE);
    g_signal_connect(a->iso_button, "file-set", G_CALLBACK(on_iso_set), a);
    gtk_grid_attach(GTK_GRID(grid), l, 0, row, 1, 1);
    gtk_grid_attach(GTK_GRID(grid), a->iso_button, 1, row++, 1, 1);
    a->iso_status = dim_label("");
    gtk_grid_attach(GTK_GRID(grid), a->iso_status, 1, row++, 1, 1);

    /* device */
    l = row_label("_USB stick");
    GtkWidget *devbox = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
    a->dev_combo = gtk_combo_box_text_new();
    gtk_widget_set_hexpand(a->dev_combo, TRUE);
    gtk_label_set_mnemonic_widget(GTK_LABEL(l), a->dev_combo);
    g_signal_connect(a->dev_combo, "changed", G_CALLBACK(on_changed), a);
    a->dev_refresh = gtk_button_new_from_icon_name("view-refresh-symbolic", GTK_ICON_SIZE_BUTTON);
    gtk_widget_set_tooltip_text(a->dev_refresh, "Look for USB sticks again");
    g_signal_connect(a->dev_refresh, "clicked", G_CALLBACK(on_refresh), a);
    gtk_box_pack_start(GTK_BOX(devbox), a->dev_combo, TRUE, TRUE, 0);
    gtk_box_pack_start(GTK_BOX(devbox), a->dev_refresh, FALSE, FALSE, 0);
    gtk_grid_attach(GTK_GRID(grid), l, 0, row, 1, 1);
    gtk_grid_attach(GTK_GRID(grid), devbox, 1, row++, 1, 1);
    a->dev_status = dim_label("");
    gtk_grid_attach(GTK_GRID(grid), a->dev_status, 1, row++, 1, 1);

    /* live user */
    GtkWidget *sec = gtk_label_new("Live user");
    gtk_label_set_xalign(GTK_LABEL(sec), 0);
    gtk_style_context_add_class(gtk_widget_get_style_context(sec), "section");
    gtk_grid_attach(GTK_GRID(grid), gtk_separator_new(GTK_ORIENTATION_HORIZONTAL), 0, row++, 2, 1);
    gtk_grid_attach(GTK_GRID(grid), sec, 0, row++, 2, 1);

    l = row_label("User _name");
    a->user_entry = gtk_entry_new();
    gtk_entry_set_max_length(GTK_ENTRY(a->user_entry), 32);
    gtk_entry_set_placeholder_text(GTK_ENTRY(a->user_entry), "e.g. leon");
    gtk_label_set_mnemonic_widget(GTK_LABEL(l), a->user_entry);
    g_signal_connect(a->user_entry, "changed", G_CALLBACK(on_changed), a);
    gtk_grid_attach(GTK_GRID(grid), l, 0, row, 1, 1);
    gtk_grid_attach(GTK_GRID(grid), a->user_entry, 1, row++, 1, 1);

    l = row_label("_Password");
    a->pass_entry = gtk_entry_new();
    gtk_entry_set_visibility(GTK_ENTRY(a->pass_entry), FALSE);
    gtk_entry_set_input_purpose(GTK_ENTRY(a->pass_entry), GTK_INPUT_PURPOSE_PASSWORD);
    gtk_label_set_mnemonic_widget(GTK_LABEL(l), a->pass_entry);
    g_signal_connect(a->pass_entry, "changed", G_CALLBACK(on_changed), a);
    gtk_grid_attach(GTK_GRID(grid), l, 0, row, 1, 1);
    gtk_grid_attach(GTK_GRID(grid), a->pass_entry, 1, row++, 1, 1);

    l = row_label("_Repeat password");
    a->pass2_entry = gtk_entry_new();
    gtk_entry_set_visibility(GTK_ENTRY(a->pass2_entry), FALSE);
    gtk_entry_set_input_purpose(GTK_ENTRY(a->pass2_entry), GTK_INPUT_PURPOSE_PASSWORD);
    gtk_entry_set_activates_default(GTK_ENTRY(a->pass2_entry), TRUE);
    gtk_label_set_mnemonic_widget(GTK_LABEL(l), a->pass2_entry);
    g_signal_connect(a->pass2_entry, "changed", G_CALLBACK(on_changed), a);
    gtk_grid_attach(GTK_GRID(grid), l, 0, row, 1, 1);
    gtk_grid_attach(GTK_GRID(grid), a->pass2_entry, 1, row++, 1, 1);

    a->show_pass = gtk_check_button_new_with_mnemonic("_Show password");
    g_signal_connect(a->show_pass, "toggled", G_CALLBACK(on_show_pass), a);
    gtk_grid_attach(GTK_GRID(grid), a->show_pass, 1, row++, 1, 1);

    a->kbd_warning = dim_label("Heads-up: the live desktop uses the US keyboard layout. Letters such as y/z "
                               "and most symbols sit on other keys on Slovak, Czech, German or French "
                               "keyboards, so type this password accordingly at the login or lock screen.");
    gtk_style_context_add_class(gtk_widget_get_style_context(a->kbd_warning), "warn");
    gtk_widget_set_no_show_all(a->kbd_warning, TRUE);
    gtk_grid_attach(GTK_GRID(grid), a->kbd_warning, 1, row++, 1, 1);

    a->autologin = gtk_check_button_new_with_mnemonic("_Log in automatically");
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(a->autologin), TRUE);
    gtk_widget_set_tooltip_text(a->autologin,
        "On: the desktop starts without asking; the password is still used for the lock screen and root.\n"
        "Off: the login screen asks for the user name and password at every boot.");
    gtk_grid_attach(GTK_GRID(grid), a->autologin, 1, row++, 1, 1);

    /* persistence */
    gtk_grid_attach(GTK_GRID(grid), gtk_separator_new(GTK_ORIENTATION_HORIZONTAL), 0, row++, 2, 1);
    a->persist = gtk_check_button_new_with_mnemonic("_Encrypted persistence (keep files and settings)");
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(a->persist), TRUE);
    g_signal_connect(a->persist, "toggled", G_CALLBACK(on_changed), a);
    gtk_grid_attach(GTK_GRID(grid), a->persist, 0, row++, 2, 1);
    GtkWidget *pd = dim_label("Uses the rest of the stick. GoonR OS asks you to choose its passphrase on the "
                              "first boot (LUKS2, AES-XTS, Argon2id). Without it every boot starts fresh.");
    gtk_grid_attach(GTK_GRID(grid), pd, 0, row++, 2, 1);

    /* progress */
    a->progress = gtk_progress_bar_new();
    gtk_progress_bar_set_show_text(GTK_PROGRESS_BAR(a->progress), TRUE);
    gtk_widget_set_no_show_all(a->progress, TRUE);
    gtk_box_pack_start(GTK_BOX(body), a->progress, FALSE, FALSE, 0);
    a->status = dim_label("");
    gtk_box_pack_start(GTK_BOX(body), a->status, FALSE, FALSE, 0);

    /* buttons */
    GtkWidget *bb = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
    a->hint = gtk_label_new("");
    gtk_label_set_xalign(GTK_LABEL(a->hint), 0);
    gtk_label_set_line_wrap(GTK_LABEL(a->hint), TRUE);
    gtk_label_set_max_width_chars(GTK_LABEL(a->hint), 46);
    gtk_style_context_add_class(gtk_widget_get_style_context(a->hint), "hint");
    a->quit_button = gtk_button_new_with_mnemonic("_Quit");
    g_signal_connect(a->quit_button, "clicked", G_CALLBACK(on_quit), a);
    a->cancel_button = gtk_button_new_with_mnemonic("_Cancel");
    gtk_widget_set_no_show_all(a->cancel_button, TRUE);
    g_signal_connect(a->cancel_button, "clicked", G_CALLBACK(on_cancel), a);
    a->flash_button = gtk_button_new_with_mnemonic("_Install");
    gtk_style_context_add_class(gtk_widget_get_style_context(a->flash_button), "suggested-action");
    gtk_widget_set_can_default(a->flash_button, TRUE);
    g_signal_connect(a->flash_button, "clicked", G_CALLBACK(on_flash), a);
    gtk_box_pack_start(GTK_BOX(bb), a->hint, TRUE, TRUE, 0);
    gtk_box_pack_end(GTK_BOX(bb), a->flash_button, FALSE, FALSE, 0);
    gtk_box_pack_end(GTK_BOX(bb), a->cancel_button, FALSE, FALSE, 0);
    gtk_box_pack_end(GTK_BOX(bb), a->quit_button, FALSE, FALSE, 0);
    gtk_box_pack_end(GTK_BOX(body), bb, FALSE, FALSE, 0);

    gtk_widget_show_all(a->window);
    gtk_window_set_default(GTK_WINDOW(a->window), a->flash_button);
}

static void on_activate(GtkApplication *gapp, gpointer ud)
{
    App *a = ud;
    if (a->window) { gtk_window_present(GTK_WINDOW(a->window)); return; }
    build_ui(gapp, a);

    const char *iso = g_getenv("GOONR_TEST_ISO");
    char *def = iso ? g_strdup(iso) : find_default_iso();
    if (def) gtk_file_chooser_set_filename(GTK_FILE_CHOOSER(a->iso_button), def);
    set_iso(a, def);
    g_free(def);
    refresh_devices(a, TRUE);
    g_timeout_add_seconds(2, poll_devices, a);
    gtk_widget_grab_focus(a->user_entry);

    if (a->autorun) {
        gtk_entry_set_text(GTK_ENTRY(a->user_entry), g_getenv("GOONR_TEST_USER") ? g_getenv("GOONR_TEST_USER") : "");
        const char *pw = g_getenv("GOONR_TEST_PASSWORD") ? g_getenv("GOONR_TEST_PASSWORD") : "";
        gtk_entry_set_text(GTK_ENTRY(a->pass_entry), pw);
        gtk_entry_set_text(GTK_ENTRY(a->pass2_entry), pw);
        gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(a->autologin),
                                     g_strcmp0(g_getenv("GOONR_TEST_AUTOLOGIN"), "0") != 0);
        gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(a->persist),
                                     g_strcmp0(g_getenv("GOONR_TEST_PERSIST"), "0") != 0);
        gtk_combo_box_set_active(GTK_COMBO_BOX(a->dev_combo), 0);   /* the test image */
        g_timeout_add(300, autorun_start, a);
    } else if (g_getenv("GOONR_INSTALLER_SCREENSHOT")) {
        g_timeout_add(1200, screenshot_and_quit, a);
    }
}

int main(int argc, char **argv)
{
#ifdef G_OS_WIN32
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
    /* Render text with FreeType/fontconfig (bundled etc/fonts, reading the
     * Windows font folder) instead of DirectWrite: verified to render
     * correctly everywhere we can test, including Wine, where DirectWrite
     * drops glyphs. */
    if (!g_getenv("PANGOCAIRO_BACKEND")) g_setenv("PANGOCAIRO_BACKEND", "fc", TRUE);
#else
    if (argc >= 2 && !strcmp(argv[1], "--askpass")) return run_askpass(argc, argv);
    /* AppRun asks whether the program loads with this host's libraries. */
    if (argc >= 2 && !strcmp(argv[1], "--probe")) {
        /* Broken by ld.so in glibc < 2.36 on aarch64; GLib would abort. */
        if (getauxval(AT_PAGESZ) == 0) { puts("GOONR-PROBE FAILED: getauxval"); return 1; }
        puts("GOONR-PROBE OK");
        return 0;
    }
#endif
    App *a = g_new0(App, 1);
    a->pre_ready = g_string_new(NULL);
    a->exit_code = 0;
    const char *tt = g_getenv("GOONR_INSTALLER_TEST_TARGET");
    if (tt && *tt) a->test_target = g_strdup(tt);
    a->autorun = a->test_target && g_strcmp0(g_getenv("GOONR_INSTALLER_AUTORUN"), "1") == 0;

    GtkApplication *gapp = gtk_application_new("org.goonr.Installer", G_APPLICATION_NON_UNIQUE);
    g_signal_connect(gapp, "activate", G_CALLBACK(on_activate), a);
    int st = g_application_run(G_APPLICATION(gapp), 1, argv);   /* our flags are env, not argv */
    g_object_unref(gapp);
    return st ? st : a->exit_code;
}
