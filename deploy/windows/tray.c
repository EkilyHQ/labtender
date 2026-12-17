// User-session companion. No access to the Labtender data directory.
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <shellapi.h>
#include <strsafe.h>

#define TRAY_MSG (WM_APP + 8)
#define DASHBOARD L"http://127.0.0.1:8080/"
#define RUN_KEY L"Software\\Microsoft\\Windows\\CurrentVersion\\Run"
static NOTIFYICONDATAW icon;
static UINT taskbar;
static BOOL added;
static WCHAR installed[MAX_PATH];

static LPCWSTR service_state(void) {
    SC_HANDLE manager = OpenSCManagerW(NULL, NULL, SC_MANAGER_CONNECT);
    if (!manager) return L"无法查询服务";
    SC_HANDLE service = OpenServiceW(manager, L"Labtender", SERVICE_QUERY_STATUS);
    SERVICE_STATUS status;
    BOOL ok = service && QueryServiceStatus(service, &status);
    if (service) CloseServiceHandle(service);
    CloseServiceHandle(manager);
    if (!ok) return L"无法查询服务";
    switch (status.dwCurrentState) {
        case SERVICE_RUNNING: return L"服务运行中";
        case SERVICE_STOPPED: return L"服务已停止";
        case SERVICE_START_PENDING: return L"服务正在启动";
        case SERVICE_STOP_PENDING: return L"服务正在停止";
        case SERVICE_PAUSED: return L"服务已暂停";
        default: return L"服务正在切换";
    }
}

static void refresh(void) {
    WCHAR tip[128];
    StringCchPrintfW(tip, 128, L"Labtender · %s", service_state());
    if (added && !lstrcmpW(icon.szTip, tip)) return;
    StringCchCopyW(icon.szTip, 128, tip);
    added = Shell_NotifyIconW(added ? NIM_MODIFY : NIM_ADD, &icon);
}

static void dashboard(void) {
    ShellExecuteW(NULL, L"open", DASHBOARD, NULL, NULL, SW_SHOWNORMAL);
}

static LRESULT CALLBACK events(HWND w, UINT msg, WPARAM wp, LPARAM lp) {
    if (taskbar && msg == taskbar) {
        added = FALSE;
        refresh();
        return 0;
    }
    switch (msg) {
        case WM_TIMER: {
            // Session 0 setup cannot contact interactive desktops. Follow only
            // the machine-wide installer registration inside Program Files.
            WCHAR command[MAX_PATH + 4];
            DWORD size = sizeof(command);
            LONG rc = RegGetValueW(HKEY_LOCAL_MACHINE, RUN_KEY, L"LabtenderTray",
                                   RRF_RT_REG_SZ, NULL, command, &size);
            if (rc == ERROR_FILE_NOT_FOUND) { DestroyWindow(w); return 0; }
            if (rc == ERROR_SUCCESS && lstrcmpiW(command, installed)) {
                PROCESS_INFORMATION pi;
                STARTUPINFOW si = {sizeof(si)};
                if (CreateProcessW(NULL,command,NULL,NULL,FALSE,0,NULL,NULL,&si,&pi)) {
                    CloseHandle(pi.hThread);
                    CloseHandle(pi.hProcess);
                    DestroyWindow(w);
                    return 0;
                }
            }
            refresh();
            return 0;
        }
        case TRAY_MSG:
            if (lp == WM_LBUTTONDBLCLK) dashboard();
            if (lp == WM_RBUTTONUP) {
                POINT p;
                GetCursorPos(&p);
                HMENU menu = CreatePopupMenu();
                AppendMenuW(menu, MF_GRAYED, 0, service_state());
                AppendMenuW(menu, MF_STRING, 1, L"打开看板");
                AppendMenuW(menu, MF_STRING, 2, L"退出托盘（服务继续运行）");
                SetForegroundWindow(w);
                int choice = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                                             p.x, p.y, 0, w, NULL);
                DestroyMenu(menu);
                PostMessageW(w, WM_NULL, 0, 0);
                if (choice == 1) dashboard();
                if (choice == 2) DestroyWindow(w);
            }
            return 0;
        case WM_DESTROY:
            KillTimer(w, 1);
            Shell_NotifyIconW(NIM_DELETE, &icon);
            DestroyIcon(icon.hIcon);
            PostQuitMessage(0);
            return 0;
    }
    return DefWindowProcW(w, msg, wp, lp);
}

int WINAPI WinMain(HINSTANCE instance, HINSTANCE prev, LPSTR cmd, int show) {
    WCHAR path[MAX_PATH], mutex[MAX_PATH];
    DWORD length = GetModuleFileNameW(NULL, path, MAX_PATH);
    if (!length || length >= MAX_PATH) return 1;
    StringCchPrintfW(installed, MAX_PATH, L"\"%s\"", path);
    WCHAR *name = wcsrchr(path, L'\\');
    if (!name) return 1;
    StringCchPrintfW(mutex, MAX_PATH, L"Local\\%s", name+1);
    HANDLE single = CreateMutexW(NULL, FALSE, mutex);
    if (!single || GetLastError() == ERROR_ALREADY_EXISTS) return 0;
    name[1] = 0;
    StringCchCatW(path, MAX_PATH, L"app\\mark.ico");
    WNDCLASSW wc = {0};
    wc.lpfnWndProc = events;
    wc.hInstance = instance;
    wc.lpszClassName = L"LabtenderTray";
    if (!RegisterClassW(&wc)) return 1;
    HWND w = CreateWindowW(wc.lpszClassName, L"Labtender", 0, 0,0,0,0,NULL,NULL,instance,NULL);
    if (!w) return 1;
    taskbar = RegisterWindowMessageW(L"TaskbarCreated");
    icon.cbSize = sizeof(icon);
    icon.hWnd = w;
    icon.uID = 1;
    icon.uFlags = NIF_ICON | NIF_MESSAGE | NIF_TIP;
    icon.uCallbackMessage = TRAY_MSG;
    icon.hIcon = LoadImageW(NULL, path, IMAGE_ICON, GetSystemMetrics(SM_CXSMICON),
                           GetSystemMetrics(SM_CYSMICON), LR_LOADFROMFILE);
    if (!icon.hIcon) icon.hIcon = CopyIcon(LoadIconW(NULL, IDI_APPLICATION));
    refresh();
    SetTimer(w, 1, 4000, NULL);
    MSG msg;
    while (GetMessageW(&msg,NULL,0,0)>0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    CloseHandle(single);
    return 0;
}
