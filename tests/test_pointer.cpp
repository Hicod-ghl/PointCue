// No desktop input or hooks. Exercise just the button state transitions.
#include <cassert>
#include "../pointer.cpp"

int main() {
    Buttons b;
    assert(b.route(WM_RBUTTONDOWN, false, false) == 0);
    assert(b.route(WM_RBUTTONUP, false, false) == 0);
    assert(b.route(WM_LBUTTONDOWN, false, false) == 0);
    assert(b.route(WM_MOUSEMOVE, false, false) == 0);
    assert(b.route(WM_LBUTTONUP, false, false) == 0);
    assert(b.route(WM_LBUTTONDOWN, true, false) == 0);
    assert(b.route(WM_MOUSEMOVE, false, false) == 0);
    assert(b.route(WM_LBUTTONUP, false, false) == 0);

    // Only the selected side key is intercepted. A long hold is one press.
    assert(b.route(WM_XBUTTONUP, false, false, XBUTTON2) == 0);
    assert(b.route(WM_XBUTTONDOWN, false, false, XBUTTON1) == 0);
    assert(b.route(WM_XBUTTONUP, false, false, XBUTTON1) == 0);
    assert(b.route(WM_XBUTTONDOWN, false, false, XBUTTON2) == 7);
    assert(b.route(WM_XBUTTONDOWN, false, true, XBUTTON2) == -1);
    assert(b.route(WM_XBUTTONDOWN, false, true, XBUTTON1) == 0);
    assert(b.route(WM_XBUTTONUP, false, true, XBUTTON1) == 0);
    assert(b.route(WM_XBUTTONUP, false, true, XBUTTON2) == -1);
    assert(b.route(WM_XBUTTONDOWN, false, true, XBUTTON2) == 7);
    setToggleButton(XBUTTON1);
    assert(b.route(WM_XBUTTONUP, false, false, XBUTTON2) == -1);
    assert(b.route(WM_XBUTTONDOWN, false, false, XBUTTON2) == 0);
    assert(b.route(WM_XBUTTONUP, false, false, XBUTTON2) == 0);
    assert(b.route(WM_XBUTTONDOWN, false, false, XBUTTON1) == 7);
    assert(b.route(WM_XBUTTONUP, false, true, XBUTTON1) == -1);
    setToggleButton(XBUTTON2);

    // Directly feed the callback like Windows would, without a desktop hook.
    MSLLHOOKSTRUCT event{};
    event.mouseData = MAKELONG(0, XBUTTON2);
    event.pt = {125, 250};
    for (int i = 0; i < 2; ++i) {
        setRecording(i);
        assert(onMouse(HC_ACTION, WM_XBUTTONDOWN, reinterpret_cast<LPARAM>(&event)) == 1);
        assert(onMouse(HC_ACTION, WM_XBUTTONUP, reinterpret_cast<LPARAM>(&event)) == 1);
    }
    Sample out[3]{};
    assert(readPointer(out, 3) == 2);
    for (int i = 0; i < 2; ++i) {
        assert(out[i].phase == 7 && !out[i].alt && !out[i].x && !out[i].y);
    }
    setRecording(0);

    // Ordinary drags have no right-button interception, even during recording.
    assert(b.route(WM_LBUTTONDOWN, false, true) == 1);
    assert(b.route(WM_RBUTTONDOWN, false, true) == 0);
    assert(b.route(WM_RBUTTONUP, false, true) == 0);
    assert(b.route(WM_LBUTTONUP, false, true) == 3);

    // Keep the circle/arrow chord available during recording.
    assert(b.route(WM_LBUTTONDOWN, true, true) == 1);
    assert(b.route(WM_RBUTTONDOWN, false, true) == 4);
    assert(b.route(WM_RBUTTONUP, false, true) == -1);
    assert(b.route(WM_MOUSEMOVE, false, true) == 2);
    assert(b.route(WM_LBUTTONUP, false, true) == 3);
    assert(!b.held && !b.drawing && !b.rightOwned);

    // Ending a take mid-stroke must still swallow the paired left release.
    assert(b.route(WM_LBUTTONDOWN, true, true) == 1);
    assert(b.route(WM_XBUTTONDOWN, false, true, XBUTTON2) == 7);
    assert(b.route(WM_XBUTTONUP, false, false, XBUTTON2) == -1);
    assert(b.route(WM_LBUTTONUP, false, false) == 3);
    assert(!b.held && !b.drawing);

    // Releasing the left button before refining no longer loses the right click.
    assert(b.route(WM_LBUTTONDOWN, true, true) == 1);
    assert(b.route(WM_LBUTTONUP, false, true) == 3);
    assert(b.route(WM_RBUTTONDOWN, true, true) == 5);
    assert(b.route(WM_MOUSEMOVE, false, true) == 2);
    assert(b.route(WM_RBUTTONUP, false, true) == 6);
    assert(!b.held && !b.rightDrawing);
    assert(b.route(WM_RBUTTONDOWN, true, false) == 0);
    assert(b.route(WM_RBUTTONUP, false, false) == 0);
    assert(b.route(WM_RBUTTONDOWN, false, true) == 0);
    assert(b.route(WM_RBUTTONUP, false, true) == 0);
    assert(b.route(WM_RBUTTONDOWN, true, true) == 5);
    assert(b.route(WM_LBUTTONDOWN, true, true) == -1);
    assert(b.route(WM_RBUTTONUP, false, false) == -1);
    assert(b.route(WM_LBUTTONUP, false, false) == -1);
    assert(!b.held && !b.drawing && !b.rightDrawing && !b.leftOwned);

    assert(b.route(WM_LBUTTONDOWN, true, true) == 1);
    assert(b.route(WM_RBUTTONDOWN, false, true) == 4);
    assert(b.route(WM_LBUTTONUP, false, true) == 3);
    assert(b.route(WM_RBUTTONUP, false, false) == -1);
    assert(b.route(WM_RBUTTONDOWN, false, false) == 0);
    assert(b.route(WM_RBUTTONUP, false, false) == 0);
    assert(!b.held && !b.drawing && !b.rightOwned);
}
