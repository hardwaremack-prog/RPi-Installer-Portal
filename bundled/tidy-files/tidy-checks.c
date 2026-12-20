/* Tidy checks: a check box in front of every file in PCManFM's detailed list (View > Detailed List View).
 *
 * A small GTK 3 module. Nothing of the system is replaced: GTK loads it because ~/.config/gtk-3.0/settings.ini names it
 * (see tidy-checks), and it does nothing at all in any program but PCManFM. The box is drawn in the Name column, and a tick
 * is simply the file manager's own selection, so Copy, Cut, Rename, Trash and dragging work as they always do.
 *
 *   gcc -shared -fPIC -O2 -o libtidy-checks.so tidy-checks.c $(pkg-config --cflags --libs gtk+-3.0)
 */
#include <gtk/gtk.h>
#include <string.h>
#include <unistd.h>

#define BOX "tidy-check-box"
#define WIDTH 26

static void draw_box (GtkTreeViewColumn *col, GtkCellRenderer *box, GtkTreeModel *model, GtkTreeIter *it, gpointer data)
{
    GtkTreeSelection *sel = gtk_tree_view_get_selection (GTK_TREE_VIEW (data));
    g_object_set (box, "active", gtk_tree_selection_iter_is_selected (sel, it), NULL);
}

/* Sweeping: press and drag down or up the list to select a run of files.
 *  - from a box: ticks (or clears) every file you pass, and leaves the rest as they were
 *  - from a file's name that isn't selected yet: selects the files you pass. PCManFM would drag that one file instead.
 *    A file that is already selected can still be dragged to another folder, together with the others. */
typedef struct
{
    gboolean down, box, on, moved, blocked;     /* on: what the sweep does to a file */
    int anchor, last, y0;
    double y;
    GHashTable *base;                           /* the rows that were selected before it */
    guint timer;
} Sweep;

static void sweep_free (gpointer p)
{
    Sweep *s = p;
    if (s->timer) g_source_remove (s->timer);
    if (s->base) g_hash_table_destroy (s->base);
    g_free (s);
}

static Sweep *sweep_of (GtkWidget *w)
{
    Sweep *s = g_object_get_data (G_OBJECT (w), BOX "-sweep");
    if (!s) { s = g_new0 (Sweep, 1); g_object_set_data_full (G_OBJECT (w), BOX "-sweep", s, sweep_free); }
    return s;
}

/* GTK's own "drag this file" handlers, switched off during a sweep (ExoTreeView does the same for an empty area) */
static void block_drag (GtkWidget *w, Sweep *s, gboolean block)
{
    gpointer site = g_object_get_data (G_OBJECT (w), "gtk-site-data");
    if (s->blocked == block) return;
    if (site && block) g_signal_handlers_block_matched (w, G_SIGNAL_MATCH_DATA, 0, 0, NULL, NULL, site);
    if (site && !block) g_signal_handlers_unblock_matched (w, G_SIGNAL_MATCH_DATA, 0, 0, NULL, NULL, site);
    s->blocked = block && site;
}

static void remember_row (GtkTreeModel *m, GtkTreePath *path, GtkTreeIter *it, gpointer base)
{
    g_hash_table_add (base, GINT_TO_POINTER (gtk_tree_path_get_indices (path)[0]));
}

static void sweep_start (GtkWidget *w, Sweep *s, GtkTreePath *path, double y, gboolean box, gboolean on)
{
    if (s->base) g_hash_table_destroy (s->base);
    s->base = g_hash_table_new (NULL, NULL);
    if (box) gtk_tree_selection_selected_foreach (gtk_tree_view_get_selection (GTK_TREE_VIEW (w)), remember_row, s->base);
    s->down = TRUE; s->moved = FALSE; s->box = box; s->on = on; s->y = y; s->y0 = (int) y;
    s->anchor = s->last = gtk_tree_path_get_indices (path)[0];
}

static void sweep_stop (GtkWidget *w, Sweep *s)
{
    if (s->timer) { g_source_remove (s->timer); s->timer = 0; }
    s->down = FALSE;
    block_drag (w, s, FALSE);
}

static void set_row (GtkTreeSelection *sel, int row, gboolean on)
{
    GtkTreePath *p = gtk_tree_path_new_from_indices (row, -1);
    if (on) gtk_tree_selection_select_path (sel, p); else gtk_tree_selection_unselect_path (sel, p);
    gtk_tree_path_free (p);
}

/* bring the selection in line with where the pointer is now */
static void sweep_to_pointer (GtkWidget *w, Sweep *s)
{
    GtkTreeView *tv = GTK_TREE_VIEW (w);
    GtkTreeSelection *sel = gtk_tree_view_get_selection (tv);
    int rows = gtk_tree_model_iter_n_children (gtk_tree_view_get_model (tv), NULL);
    int h = gdk_window_get_height (gtk_tree_view_get_bin_window (tv)), now, i, lo, hi;
    GtkTreePath *path = NULL;

    if (rows < 1) return;
    if (gtk_tree_view_get_path_at_pos (tv, 1, CLAMP ((int) s->y, 0, MAX (h - 1, 0)), &path, NULL, NULL, NULL))
    {
        now = gtk_tree_path_get_indices (path)[0];
        gtk_tree_path_free (path);
    }
    else now = rows - 1;                        /* below the last file */
    if (now == s->last) return;
    lo = MIN (s->anchor, MIN (s->last, now)); hi = MIN (MAX (s->anchor, MAX (s->last, now)), rows - 1);
    for (i = lo; i <= hi; i++)
    {
        gboolean in = i >= MIN (s->anchor, now) && i <= MAX (s->anchor, now);
        set_row (sel, i, in ? s->on : g_hash_table_contains (s->base, GINT_TO_POINTER (i)));
    }
    s->last = now;
    gtk_widget_queue_draw (w);
}

/* the pointer is held above or below the list: keep scrolling */
static gboolean sweep_scroll (gpointer data)
{
    GtkWidget *w = data;
    Sweep *s = sweep_of (w);
    GtkAdjustment *adj = gtk_scrollable_get_vadjustment (GTK_SCROLLABLE (w));
    int h = gdk_window_get_height (gtk_tree_view_get_bin_window (GTK_TREE_VIEW (w)));
    double off = s->y < 0 ? s->y : s->y > h ? s->y - h : 0;
    if (!s->down || !off) { s->timer = 0; return G_SOURCE_REMOVE; }
    gtk_adjustment_set_value (adj, gtk_adjustment_get_value (adj) + CLAMP (off, -40, 40));
    sweep_to_pointer (w, s);
    return G_SOURCE_CONTINUE;
}

static gboolean moved (GtkWidget *w, GdkEventMotion *ev, gpointer data)
{
    Sweep *s = sweep_of (w);
    if (!s->down || ev->window != gtk_tree_view_get_bin_window (GTK_TREE_VIEW (w))) return FALSE;
    if (!(ev->state & GDK_BUTTON1_MASK)) { sweep_stop (w, s); return FALSE; }     /* (the release went somewhere else) */
    s->y = ev->y;
    if (!s->moved && ABS ((int) ev->y - s->y0) < 4) return TRUE;                  /* (a shaky click is still a click) */
    s->moved = TRUE;
    sweep_to_pointer (w, s);
    if (!s->timer && (s->y < 0 || s->y > gdk_window_get_height (ev->window))) s->timer = g_timeout_add (50, sweep_scroll, w);
    return TRUE;
}

static gboolean single_click (GtkWidget *w)
{
    gboolean on = FALSE;
    if (g_object_class_find_property (G_OBJECT_GET_CLASS (w), "single-click")) g_object_get (w, "single-click", &on, NULL);
    return on;
}

/* a click on a box ticks or clears that one file and leaves the others alone */
static gboolean pressed (GtkWidget *w, GdkEventButton *ev, gpointer data)
{
    GtkTreeView *tv = GTK_TREE_VIEW (w);
    GtkTreeViewColumn *col = NULL;
    GtkTreePath *path = NULL;
    GtkTreeSelection *sel = gtk_tree_view_get_selection (tv);
    Sweep *s = sweep_of (w);
    int x = 0, y = 0;
    gboolean ours, was;

    sweep_stop (w, s);
    if (ev->button != 1 || ev->window != gtk_tree_view_get_bin_window (tv) || gtk_tree_selection_get_mode (sel) != GTK_SELECTION_MULTIPLE) return FALSE;
    if (!gtk_tree_view_get_path_at_pos (tv, (int) ev->x, (int) ev->y, &path, &col, &x, &y)) return FALSE;
    if (!col || !g_object_get_data (G_OBJECT (col), BOX)) { gtk_tree_path_free (path); return FALSE; }
    ours = x >= 0 && x < WIDTH + 2;
    was = gtk_tree_selection_path_is_selected (sel, path);
    if (ours && ev->type == GDK_BUTTON_PRESS)       /* (the second and third press of a fast click are only swallowed) */
    {
        if (!gtk_widget_has_focus (w)) gtk_widget_grab_focus (w);
        sweep_start (w, s, path, ev->y, TRUE, !was);
        block_drag (w, s, TRUE);
        if (was) gtk_tree_selection_unselect_path (sel, path);
        else gtk_tree_selection_select_path (sel, path);
        gtk_widget_queue_draw (w);
    }
    else if (!ours && ev->type == GDK_BUTTON_PRESS && !was && !(ev->state & gtk_accelerator_get_default_mod_mask ()) && !single_click (w))
    {
        sweep_start (w, s, path, ev->y, FALSE, TRUE);
        block_drag (w, s, TRUE);                    /* the press itself goes on to the file manager, which selects the file */
    }
    if (ours) g_object_set_data (G_OBJECT (w), BOX "-down", GINT_TO_POINTER (1));
    gtk_tree_path_free (path);
    return ours;
}

/* the file manager narrows the selection to one file when the button comes up: not after a click on a box or a sweep */
static gboolean released (GtkWidget *w, GdkEventButton *ev, gpointer data)
{
    Sweep *s = sweep_of (w);
    gboolean swept = s->down && s->moved;
    if (ev->button != 1) return FALSE;
    sweep_stop (w, s);
    if (swept) ev->state |= GDK_SHIFT_MASK;         /* (with Shift held it leaves the selection alone) */
    if (!g_object_get_data (G_OBJECT (w), BOX "-down")) return FALSE;
    g_object_set_data (G_OBJECT (w), BOX "-down", NULL);
    return TRUE;
}

/* the Name column is the one with the file's icon in it */
static gboolean is_name_column (GtkTreeViewColumn *col)
{
    GList *cells = gtk_cell_layout_get_cells (GTK_CELL_LAYOUT (col)), *l;
    gboolean yes = FALSE;
    for (l = cells; l; l = l->next) if (!g_strcmp0 (G_OBJECT_TYPE_NAME (l->data), "FmCellRendererPixbuf")) yes = TRUE;
    g_list_free (cells);
    return yes;
}

static void add_boxes (GtkTreeView *tv, gpointer data)
{
    GList *cols = gtk_tree_view_get_columns (tv), *l;
    for (l = cols; l; l = l->next)
    {
        GtkTreeViewColumn *col = l->data;
        GtkCellRenderer *box;
        if (g_object_get_data (G_OBJECT (col), BOX) || !is_name_column (col)) continue;
        box = gtk_cell_renderer_toggle_new ();
        gtk_cell_renderer_set_fixed_size (box, WIDTH, -1);
        gtk_cell_layout_pack_start (GTK_CELL_LAYOUT (col), box, FALSE);
        gtk_cell_layout_reorder (GTK_CELL_LAYOUT (col), box, 0);
        gtk_tree_view_column_set_cell_data_func (col, box, draw_box, tv, NULL);
        g_object_set_data (G_OBJECT (col), BOX, box);
    }
    g_list_free (cols);
}

static gboolean mapped (GSignalInvocationHint *hint, guint n, const GValue *v, gpointer data)
{
    GObject *o = n ? g_value_get_object (v) : NULL;
    if (o && GTK_IS_TREE_VIEW (o) && strstr (G_OBJECT_TYPE_NAME (o), "ExoTreeView"))
    {
        if (!g_object_get_data (o, BOX))
        {
            g_object_set_data (o, BOX, GINT_TO_POINTER (1));
            g_signal_connect (o, "button-press-event", G_CALLBACK (pressed), NULL);
            g_signal_connect (o, "button-release-event", G_CALLBACK (released), NULL);
            g_signal_connect (o, "motion-notify-event", G_CALLBACK (moved), NULL);
            g_signal_connect (o, "columns-changed", G_CALLBACK (add_boxes), NULL);
        }
        add_boxes (GTK_TREE_VIEW (o), NULL);
    }
    return TRUE;
}

G_MODULE_EXPORT void gtk_module_init (gint *argc, gchar ***argv)
{
    static gboolean done = FALSE;
    char exe[512];
    ssize_t n = readlink ("/proc/self/exe", exe, sizeof exe - 1);
    if (done || n <= 0) return;
    exe[n] = 0;
    if (!strstr (strrchr (exe, '/') ? strrchr (exe, '/') : exe, "pcmanfm")) return;
    done = TRUE;
    g_type_class_unref (g_type_class_ref (GTK_TYPE_WIDGET));
    g_signal_add_emission_hook (g_signal_lookup ("map", GTK_TYPE_WIDGET), 0, mapped, NULL, NULL);
}

/* it has to stay loaded: the hook above lives in it */
G_MODULE_EXPORT const gchar *g_module_check_init (GModule *m) { g_module_make_resident (m); return NULL; }
