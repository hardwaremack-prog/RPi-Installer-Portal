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

/* a click on a box ticks or clears that one file and leaves the others alone */
static gboolean pressed (GtkWidget *w, GdkEventButton *ev, gpointer data)
{
    GtkTreeView *tv = GTK_TREE_VIEW (w);
    GtkTreeViewColumn *col = NULL;
    GtkTreePath *path = NULL;
    GtkTreeSelection *sel;
    int x = 0, y = 0;
    gboolean ours;

    if (ev->button != 1 || ev->window != gtk_tree_view_get_bin_window (tv)) return FALSE;
    if (!gtk_tree_view_get_path_at_pos (tv, (int) ev->x, (int) ev->y, &path, &col, &x, &y)) return FALSE;
    sel = gtk_tree_view_get_selection (tv);
    ours = col && g_object_get_data (G_OBJECT (col), BOX) && x >= 0 && x < WIDTH + 2 && gtk_tree_selection_get_mode (sel) == GTK_SELECTION_MULTIPLE;
    if (ours && ev->type == GDK_BUTTON_PRESS)       /* (the second and third press of a fast click are only swallowed) */
    {
        if (!gtk_widget_has_focus (w)) gtk_widget_grab_focus (w);
        if (gtk_tree_selection_path_is_selected (sel, path)) gtk_tree_selection_unselect_path (sel, path);
        else gtk_tree_selection_select_path (sel, path);
        gtk_widget_queue_draw (w);
    }
    if (ours) g_object_set_data (G_OBJECT (w), BOX "-down", GINT_TO_POINTER (1));
    gtk_tree_path_free (path);
    return ours;
}

/* the file manager narrows the selection to one file when the button comes up: not after a click on a box */
static gboolean released (GtkWidget *w, GdkEventButton *ev, gpointer data)
{
    if (ev->button != 1 || !g_object_get_data (G_OBJECT (w), BOX "-down")) return FALSE;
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
