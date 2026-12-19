// SPDX-License-Identifier: GPL-2.0-or-later
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const CLIENT = 'io.github.heychat.Ubuntu';
const PATH = '/io/github/heychat/Windows';
const XML = `<node>
    <interface name="io.github.heychat.Windows">
        <method name="Snapshot">
            <arg direction="out" type="u" name="active"/>
            <arg direction="out" type="au" name="workspaceIds"/>
            <arg direction="out" type="a(ussubbbb)" name="windows"/>
        </method>
        <method name="Apply">
            <arg direction="in" type="s" name="operation"/>
            <arg direction="in" type="u" name="window"/>
            <arg direction="in" type="u" name="workspaceId"/>
            <arg direction="out" type="b" name="accepted"/>
        </method>
    </interface>
</node>`;

function appWindows() {
    const tracker = Shell.WindowTracker.get_default();
    const results = [];
    for (const win of global.display.get_tab_list(Meta.TabList.NORMAL_ALL, null)) {
        if (win.get_window_type() !== Meta.WindowType.NORMAL || win.is_skip_taskbar())
            continue;
        const app = tracker.get_window_app(win);
        const id = app?.get_id() || win.get_gtk_application_id() || '';
        if (win.get_gtk_application_id() === CLIENT || id === CLIENT + '.desktop' ||
            id === 'heychat.desktop')
            continue;
        // Never expose document or page titles, including window-backed Shell.App names.
        const name = app && !app.is_window_backed() ? app.get_name() : win.get_wm_class();
        results.push({win, id, name: name || 'Application'});
    }
    return results;
}

function snapshot(spaces) {
    const manager = global.workspace_manager;
    // Dynamic workspaces are renumbered when empty ones disappear. Keep a
    // stable handle for each live destination across requests and readback.
    const current = new Map();
    for (let i = 0; i < manager.get_n_workspaces(); i++) {
        const workspace = manager.get_workspace_by_index(i);
        current.set(workspace, spaces.ids.get(workspace) ?? ++spaces.sequence);
    }
    spaces.ids = current;
    const rows = appWindows().map(({win, id, name}) => [
        win.get_stable_sequence(), name, id,
        win.is_on_all_workspaces() ? 0 : win.get_workspace().index() + 1,
        win.has_focus(), win.minimized,
        win.is_maximized ? win.is_maximized() : win.get_maximized() === Meta.MaximizeFlags.BOTH,
        win.is_fullscreen(),
    ]);
    return [manager.get_active_workspace_index() + 1, [...current.values()], rows];
}

function apply(spaces, op, windowId, workspaceId) {
    const manager = global.workspace_manager;
    const stamp = global.get_current_time();
    const dest = [...spaces.ids].find(([, id]) => id === workspaceId)?.[0];
    if (dest && (dest.index() < 0 || manager.get_workspace_by_index(dest.index()) !== dest))
        return false;
    if (op === 'switch' && dest && windowId === 0) {
        dest.activate(stamp);
        return true;
    }
    const entry = appWindows().find(({win}) => win.get_stable_sequence() === windowId);
    if (!entry)
        return false;
    const {win} = entry;
    if (op !== 'focus' && win.has_attached_dialogs())
        return false;
    switch (op) {
    case 'focus':
        Main.activateWindow(win, stamp);
        break;
    case 'minimize':
        if (!win.can_minimize())
            return false;
        win.minimize();
        break;
    case 'maximize':
        if (!win.can_maximize())
            return false;
        if (win.is_fullscreen())
            win.unmake_fullscreen();
        win.unminimize();
        // Mutter 49 removed the flags argument.
        if (win.is_maximized)
            win.maximize();
        else
            win.maximize(Meta.MaximizeFlags.BOTH);
        break;
    case 'restore':
        if (win.is_fullscreen())
            win.unmake_fullscreen();
        win.unminimize();
        if (win.is_maximized)
            win.unmaximize();
        else
            win.unmaximize(Meta.MaximizeFlags.BOTH);
        break;
    case 'fullscreen':
        win.unminimize();
        win.make_fullscreen();
        break;
    case 'exit_fullscreen':
        win.unmake_fullscreen();
        break;
    case 'close':
        if (!win.can_close())
            return false;
        win.delete(stamp);
        break;
    case 'move':
        if (!dest || win.is_on_all_workspaces())
            return false;
        win.change_workspace(dest);
        break;
    default:
        return false;
    }
    return true;
}

export default class HeyChatWindows extends Extension {
    enable() {
        this._owner = null;
        this._spaces = {ids: new Map(), sequence: 0};
        this._watch = Gio.bus_watch_name_on_connection(Gio.DBus.session, CLIENT,
            Gio.BusNameWatcherFlags.NONE,
            (_bus, _name, owner) => { this._owner = owner; },
            () => { this._owner = null; });
        this._object = Gio.DBusExportedObject.wrapJSObject(XML, this);
        this._object.export(Gio.DBus.session, PATH);
    }

    _reply(invocation, type, action) {
        if (!this._owner || invocation.get_sender() !== this._owner ||
            Main.sessionMode.isLocked || Main.sessionMode.isGreeter) {
            invocation.return_dbus_error('org.freedesktop.DBus.Error.AccessDenied',
                'Requires the Hey Chat application in an unlocked session.');
            return;
        }
        try {
            invocation.return_value(new GLib.Variant(type, action()));
        } catch {
            invocation.return_dbus_error('io.github.heychat.Error.Unavailable',
                'Window information unavailable.');
        }
    }

    SnapshotAsync(_args, invocation) {
        this._reply(invocation, '(uaua(ussubbbb))', () => snapshot(this._spaces));
    }

    ApplyAsync(args, invocation) {
        this._reply(invocation, '(b)', () => [apply(this._spaces, ...args)]);
    }

    disable() {
        this._object.unexport();
        this._object = null;
        Gio.bus_unwatch_name(this._watch);
        this._watch = 0;
        this._owner = null;
        this._spaces = null;
    }
}
