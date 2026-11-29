"""Exercise the offline HTML in WebKitGTK using PyGObject and an X display."""
import json
from pathlib import Path
import sys
import gi
gi.require_version('Gtk', '3.0')
gi.require_version('WebKit2', '4.1')
from gi.repository import Gtk, GLib, WebKit2

html, check = map(Path, sys.argv[1:3])
window = Gtk.Window()
web = WebKit2.WebView()
window.add(web)
window.set_default_size(320, 700)
window.show_all()

widths = iter([320, 375, 390, 430, 768, 1440])
failed = []
unexpected = []


def finished(view, result, width):
    try:
        value = view.evaluate_javascript_finish(result)
        report = json.loads(value.to_string())
        if report['width'] != width:
            raise RuntimeError(f"viewport {report['width']} instead of {width}")
        if unexpected:
            raise RuntimeError('unexpected HTTP request')
        print('WebKitGTK', json.dumps(report), flush=True)
        next_check()
    except Exception as exc:
        failed.append(str(exc))
        Gtk.main_quit()


def check_now(width):
    script = 'JSON.stringify(' + check.read_text().strip() + ')'
    web.evaluate_javascript(script, -1, None, None, None, finished, width)
    return False


def next_check():
    width = next(widths, None)
    if width is None:
        Gtk.main_quit()
        return
    window.resize(width, 700)
    GLib.timeout_add(180, check_now, width)


def loaded(view, state):
    if state == WebKit2.LoadEvent.FINISHED:
        next_check()


def resource(view, resource, request):
    if request.get_uri().startswith(('http://', 'https://')):
        unexpected.append(request.get_uri())


def timeout():
    failed.append('WebKit load timed out')
    Gtk.main_quit()
    return False


web.connect('load-changed', loaded)
web.connect('resource-load-started', resource)
web.load_uri(html.resolve().as_uri())
GLib.timeout_add_seconds(15, timeout)
Gtk.main()
if failed:
    raise SystemExit(failed[0])
