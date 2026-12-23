// PointCue, Windows x64. Keep desktop mouse delivery independent of Qt and ASR.
// No keyboard hook. Outside a recording only the chosen side button enters the queue.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

struct Sample {
    ULONGLONG ms;
    LONG x, y, phase, alt;
};
static Sample samples[4096];
static SRWLOCK gate = SRWLOCK_INIT;
static unsigned head, tail;
static HANDLE worker, ready;
static HHOOK mouse;
static DWORD threadId;
static volatile LONG recording;
static volatile LONG toggleButton = XBUTTON2;
static ULONGLONG lastMove;

// Button transitions are independent of the Qt polling interval. A short
// right tap must survive a busy frame, including a right-up after left-up.
struct Buttons {
    bool held = false, drawing = false, rightOwned = false;
    bool rightDrawing = false, leftOwned = false;
    WORD sideHeld = 0;

    // 0 passes through, -1 consumes without queuing, positive values are phases.
    int route(WPARAM type, bool alt, bool active, WORD side = 0) {
        // One toggle on press. Pair the release with the original button even
        // if Qt changes the recording state or the binding before release.
        if (type == WM_XBUTTONDOWN) {
            if (sideHeld) return side == sideHeld ? -1 : 0;
            if (side != toggleButton) return 0;
            sideHeld = side;
            return 7;
        }
        if (type == WM_XBUTTONUP) {
            if (!sideHeld || sideHeld != side) return 0;
            sideHeld = 0;
            return -1;
        }
        if (type == WM_LBUTTONUP && leftOwned) {
            leftOwned = false;
            return -1;
        }
        if (type == WM_RBUTTONUP && rightOwned) {
            rightOwned = false;
            return -1;
        }
        // A separate Alt+right stroke is only available while recording.
        // Finish the owned button pair even if Alt or recording ends first.
        if (rightDrawing) {
            if (type == WM_RBUTTONUP) {
                rightDrawing = false;
                return active ? 6 : -1;
            }
            if (type == WM_LBUTTONDOWN && alt) {
                leftOwned = true;
                return -1;
            }
            return type == WM_MOUSEMOVE && active ? 2 : 0;
        }
        if (type == WM_RBUTTONDOWN && alt && active && !held && !rightOwned) {
            rightDrawing = true;
            return 5;
        }
        if (type == WM_LBUTTONDOWN) {
            drawing = active && alt;
            held = active;
            return held ? 1 : 0;
        }
        if (!active && !drawing) held = false;
        if (!held) return 0;
        if (type == WM_RBUTTONDOWN && drawing) {
            rightOwned = true;
            return 4;
        }
        if (type == WM_MOUSEMOVE) return 2;
        if (type == WM_LBUTTONUP) {
            held = false;
            drawing = false;
            return 3;
        }
        return 0;
    }
};
static Buttons buttons;

// Swallowing an Alt+mouse gesture otherwise leaves a bare Alt keystroke.
// Windows can then focus the menu instead of the editor on Alt-up.
static void keepEditorFocus() {
    INPUT pair[2]{};
    for (auto& event : pair) {
        event.type = INPUT_KEYBOARD;
        event.ki.wVk = 0xE8; // Unassigned, non-printing menu mask key.
    }
    pair[1].ki.dwFlags = KEYEVENTF_KEYUP;
    SendInput(2, pair, sizeof(INPUT));
}

static LRESULT CALLBACK onMouse(int code, WPARAM type, LPARAM data) {
    if (code == HC_ACTION) {
        bool alt = (type == WM_LBUTTONDOWN || type == WM_RBUTTONDOWN) &&
                   (GetAsyncKeyState(VK_MENU) & 0x8000) != 0;
        bool drawing = type == WM_LBUTTONDOWN ? alt : buttons.drawing || buttons.rightDrawing;
        const auto& m = *reinterpret_cast<MSLLHOOKSTRUCT*>(data);
        const int phase = buttons.route(type, alt, recording != 0, HIWORD(m.mouseData));
        if (phase < 0) return 1;
        if (phase) {
            if (phase == 5) drawing = true;
            if (drawing && (phase == 1 || phase == 5)) keepEditorFocus();
            const ULONGLONG now = GetTickCount64();
            if (phase != 2 || now != lastMove) {
                lastMove = now;
                AcquireSRWLockExclusive(&gate);
                if (tail - head >= ARRAYSIZE(samples)) ++head;
                samples[tail++ % ARRAYSIZE(samples)] = phase == 7
                    ? Sample{now, 0, 0, phase, 0}
                    : Sample{now, m.pt.x, m.pt.y, phase, drawing};
                ReleaseSRWLockExclusive(&gate);
            }
            // Suppress both ends even if Alt is released before the mouse.
            if (phase == 7 || (drawing && type != WM_MOUSEMOVE)) return 1;
        }
    }
    return CallNextHookEx(nullptr, code, type, data);
}

static DWORD WINAPI pump(void*) {
    MSG msg;
    PeekMessageW(&msg, nullptr, 0, 0, PM_NOREMOVE);
    mouse = SetWindowsHookExW(WH_MOUSE_LL, onMouse, GetModuleHandleW(nullptr), 0);
    SetEvent(ready);
    if (!mouse) return 1;
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) DispatchMessageW(&msg);
    UnhookWindowsHookEx(mouse);
    return 0;
}

extern "C" __declspec(dllexport) int startPointer() {
    if (worker) return 0;
    ready = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    if (!ready) return 0;
    buttons = {};
    head = tail = 0;
    worker = CreateThread(nullptr, 0, pump, nullptr, 0, &threadId);
    if (worker) WaitForSingleObject(ready, INFINITE);
    CloseHandle(ready);
    return worker && mouse;
}

extern "C" __declspec(dllexport) void setRecording(int value) {
    InterlockedExchange(&recording, value);
}

extern "C" __declspec(dllexport) void setToggleButton(int side) {
    if (side == XBUTTON1 || side == XBUTTON2) InterlockedExchange(&toggleButton, side);
}

extern "C" __declspec(dllexport) unsigned readPointer(Sample* out, unsigned limit) {
    unsigned n = 0;
    AcquireSRWLockExclusive(&gate);
    while (head != tail && n < limit) out[n++] = samples[head++ % ARRAYSIZE(samples)];
    ReleaseSRWLockExclusive(&gate);
    return n;
}

extern "C" __declspec(dllexport) void stopPointer() {
    setRecording(0);
    if (worker) {
        PostThreadMessageW(threadId, WM_QUIT, 0, 0);
        WaitForSingleObject(worker, INFINITE);
        CloseHandle(worker);
        worker = nullptr;
        mouse = nullptr;
    }
}
