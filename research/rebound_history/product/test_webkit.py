"""Run shared browser checks against file:// with WebKitGTK and a GTK display."""
import json
from pathlib import Path
import sys

def main(html):
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('WebKit2', '4.1')
    from gi.repository import GLib, Gtk, WebKit2

    check = Path(__file__).with_name('browser-checks.js').read_text().strip()
    web = WebKit2.WebView()
    web.get_user_content_manager().add_script(WebKit2.UserScript.new(
        "window.productErrors=[];window.addEventListener('error',e=>productErrors.push(e.message));"
        "window.addEventListener('unhandledrejection',e=>productErrors.push(String(e.reason)));",
        WebKit2.UserContentInjectedFrames.ALL_FRAMES, WebKit2.UserScriptInjectionTime.START, None, None))
    window = Gtk.Window()
    window.add(web)
    window.set_default_size(320, 850)
    window.show_all()
    widths = iter((320, 375, 390, 430, 768, 1440))
    requests, errors = [], []

    def finish(view, result, width):
        try:
            payload = json.loads(view.evaluate_javascript_finish(result).to_string())
            report = payload['report']
            if report['width'] != width or requests or payload['errors'] or not payload['local']:
                raise RuntimeError(f"browser check failed at {width}: {payload!r} {requests!r}")
            print('WebKitGTK', json.dumps({**report, 'requests': 0, 'errors': 0, 'local': True}), flush=True)
            next_width()
        except Exception as error:
            errors.append(str(error))
            Gtk.main_quit()

    def run(width):
        script = "JSON.stringify({report:" + check + ",errors:window.productErrors,local:location.protocol==='file:'})"
        web.evaluate_javascript(script, -1, None, None, None, finish, width)
        return False

    def next_width():
        width = next(widths, None)
        if width is None:
            Gtk.main_quit()
        else:
            window.resize(width, 850)
            GLib.timeout_add(220, run, width)

    def loaded(_view, state):
        if state == WebKit2.LoadEvent.FINISHED:
            next_width()

    def resource(_view, _resource, request):
        if request.get_uri().startswith(('http://', 'https://')):
            requests.append(request.get_uri())

    def timeout():
        errors.append('WebKitGTK timed out')
        Gtk.main_quit()
        return False

    web.connect('load-changed', loaded)
    web.connect('resource-load-started', resource)
    web.load_uri(Path(html).resolve().as_uri())
    GLib.timeout_add_seconds(50, timeout)
    Gtk.main()
    if errors:
        raise SystemExit(errors[0])


if __name__ == '__main__':
    main(sys.argv[1])
