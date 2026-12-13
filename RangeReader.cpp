// Read-only, per-dictation Windows UI Automation client. No traversal, document text,
// focus changes, clipboard, keyboard hooks, sockets, history files or command-line text.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <wincrypt.h>
#include <oleauto.h>
#include <uiautomation.h>
#include <wrl/client.h>
#include <algorithm>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>
using Microsoft::WRL::ComPtr;
using std::string;
using std::wstring;

namespace {
constexpr size_t limit = 220;
ComPtr<IUIAutomation> uia;

wstring decode(const string& b64) {
    BYTE buf[1200]{};
    DWORD count = sizeof buf;
    if (!CryptStringToBinaryA(b64.c_str(), DWORD(b64.size()), CRYPT_STRING_BASE64,
                              buf, &count, nullptr, nullptr)) return {};
    wchar_t wide[limit + 1]{};
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, (char*)buf, count, wide, limit);
    return wstring(wide, n);
}
string encode(const wstring& text) {
    if (text.empty()) return {};
    char bytes[1200]{}, b64[1800]{};
    DWORD length = sizeof b64;
    int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text.c_str(), int(text.size()),
                                bytes, sizeof bytes, nullptr, nullptr);
    if (!n || !CryptBinaryToStringA((BYTE*)bytes, n, CRYPT_STRING_BASE64 | CRYPT_STRING_NOCRLF,
                                    b64, &length)) throw 1;
    return b64;
}
bool valid(const wstring& value) {
    if (value.size() < 2 || value.size() > limit) return false;
    for (auto ch : value)
        if (ch < 32 || ch == 127 || (ch >= 0xd800 && ch <= 0xdfff)) return false;
    return true;
}
wstring slice(IUIAutomationTextRange* range, size_t maxlen) {
    BSTR result = nullptr;
    if (FAILED(range->GetText(int(maxlen), &result)) || !result) return {};
    wstring value(result, SysStringLen(result));
    SysFreeString(result);
    return value;
}

struct Reading {
    unsigned id = 0;
    ULONGLONG created = GetTickCount64();
    HWND hwnd = nullptr, focus = nullptr;
    DWORD pid = 0;
    int attempts = 0;
    bool initiallyEmpty = false, classic = false;
    wstring sent, last;
    ComPtr<IUIAutomationElement> owner;
    ComPtr<IUIAutomationTextRange> range;

    bool foreground() const {
#ifndef TINGYU_RANGE_FIXTURE
        if (GetForegroundWindow() != hwnd) return false;
#endif
        DWORD actual = 0;
        DWORD tid = GetWindowThreadProcessId(hwnd, &actual);
        GUITHREADINFO info = {sizeof info};
        return tid && pid == actual && GetGUIThreadInfo(tid, &info)
            && (info.flags & 0x1e) == 0 && info.hwndFocus == focus;
    }
    bool editor(ComPtr<IUIAutomationElement>& el) const {
        if (!foreground()) return false;
#ifdef TINGYU_RANGE_FIXTURE
        // The test build runs on a never-displayed desktop with no system foreground.
        wchar_t name[96]{};
        if (!GetUserObjectInformationW(GetThreadDesktop(GetCurrentThreadId()), UOI_NAME,
            name, sizeof name, nullptr) || wstring(name).rfind(L"TingYuFixture_", 0) != 0) return false;
        if (FAILED(uia->ElementFromHandle(focus, &el)) || !el) return false;
#else
        if (FAILED(uia->GetFocusedElement(&el)) || !el) return false;
        BOOL focused = FALSE;
        if (FAILED(el->get_CurrentHasKeyboardFocus(&focused)) || !focused) return false;
#endif
        int process = 0;
        CONTROLTYPEID type = 0;
        BOOL enabled = FALSE, same = FALSE;
        if (FAILED(el->get_CurrentProcessId(&process)) || static_cast<DWORD>(process) != pid ||
            FAILED(el->get_CurrentControlType(&type)) ||
            (type != UIA_EditControlTypeId && type != UIA_DocumentControlTypeId) ||
            FAILED(el->get_CurrentIsEnabled(&enabled)) || !enabled) return false;
        if (owner && (FAILED(uia->CompareElements(owner.Get(), el.Get(), &same)) || !same)) return false;
        VARIANT secure{};
        HRESULT hr = el->GetCurrentPropertyValueEx(UIA_IsPasswordPropertyId, TRUE, &secure);
        bool ok = SUCCEEDED(hr) && secure.vt == VT_BOOL && secure.boolVal == VARIANT_FALSE;
        VariantClear(&secure);
        return ok;
    }
    // Legacy one-line EDIT has no TextPattern. Accept only a field known empty before
    // insertion, still containing exactly one short dictated span. Never read a prefix
    // of a populated document or fall back to an unbounded ValuePattern.
    wstring singleLine(IUIAutomationElement* el, bool initial) {
        UIA_HWND native = nullptr;
        wchar_t cls[128]{};
        if (!initiallyEmpty || !foreground() || FAILED(el->get_CurrentNativeWindowHandle(&native))
            || native != focus || !GetClassNameW(focus, cls, 128)
            || (_wcsicmp(cls,L"Edit") && _wcsnicmp(cls, L"WindowsForms10.EDIT.",20))
            || GetWindowLongW(focus, GWL_STYLE) & (ES_PASSWORD | ES_MULTILINE | ES_READONLY))
            return {};
        DWORD_PTR len = 0, selection = 0, copied = 0;
        if (!SendMessageTimeoutW(focus, WM_GETTEXTLENGTH, 0, 0, SMTO_ABORTIFHUNG, 70, &len)
            || len < 2 || len > limit || std::abs(int(len)-int(sent.size())) > (initial ? 0 : 5)
            || !SendMessageTimeoutW(focus, EM_GETSEL, 0, 0, SMTO_ABORTIFHUNG, 70, &selection)
            || (initial && (LOWORD(selection) != len || HIWORD(selection) != len))) return {};
        wchar_t buf[limit + 1]{};
        if (!foreground() || !SendMessageTimeoutW(focus, WM_GETTEXT, len+1,
                reinterpret_cast<LPARAM>(buf), SMTO_ABORTIFHUNG, 70, &copied)
            || len != copied || !foreground()) return {};
        return wstring(buf, copied);
    }
    bool attach(ComPtr<IUIAutomationElement>& el) {
        ComPtr<IUIAutomationTextPattern> pattern;
        ComPtr<IUIAutomationTextRangeArray> ranges;
        ComPtr<IUIAutomationTextRange> part;
        int n = 0, cmp = 1, moved = 0;
        if (FAILED(el->GetCurrentPatternAs(UIA_TextPatternId, IID_PPV_ARGS(&pattern))) || !pattern) {
            if (singleLine(el.Get(), true) != sent) return false;
            classic = true;
            owner = el;
            std::cout << "READY " << id << "\n";
            return true;
        }
        if (FAILED(pattern->GetSelection(&ranges)) || !ranges
            || FAILED(ranges->get_Length(&n)) || n != 1
            || FAILED(ranges->GetElement(0, &part)) || !part
            || FAILED(part->CompareEndpoints(TextPatternRangeEndpoint_Start, part.Get(),
                                             TextPatternRangeEndpoint_End, &cmp)) || cmp) return false;
        VARIANT locked{};
        HRESULT hr = part->GetAttributeValue(UIA_IsReadOnlyAttributeId, &locked);
        bool readonly = SUCCEEDED(hr) && locked.vt == VT_BOOL && locked.boolVal;
        VariantClear(&locked);
        if (readonly || FAILED(part->MoveEndpointByUnit(TextPatternRangeEndpoint_Start,
                 TextUnit_Character, -int(sent.size()), &moved)) || moved != -int(sent.size())
                 || !foreground() || slice(part.Get(), sent.size()+1) != sent) return false;
        range = part;
        owner = el;
        std::cout << "READY " << id << "\n";
        return true;
    }
    bool poll() {
        if (GetTickCount64() - created > 45000) return false;
        ComPtr<IUIAutomationElement> el;
        if (!editor(el)) return false;
        if (!range && !classic) return attach(el) || (++attempts < 4 && GetTickCount64()-created < 1400);
        if (!foreground()) return false;
        auto value = classic ? singleLine(el.Get(), false) :
                              slice(range.Get(), std::min(limit + 1, sent.size() + 9));
        if (!valid(value) || std::abs(int(sent.size())-int(value.size())) > 8 || !foreground()) return false;
        if (value == last || (value.size() > sent.size() && value.find(sent) == 0)) return true;
        size_t lead = 0, tail = 0, common = std::min(sent.size(), value.size());
        while (lead < common && sent[lead] == value[lead]) ++lead;
        while (tail < common - lead && sent[sent.size()-tail-1] == value[value.size()-tail-1]) ++tail;
        if (lead + tail < 1) return false;
        if (value != sent && lead + tail == common) return true;
        auto delta = encode(value.substr(lead, value.size() - lead - tail));
        ComPtr<IUIAutomationElement> check;
        if (!editor(check)) return false;
        std::cout << "EDIT " << id << " " << lead << " " << tail << " " << delta << "\n";
        last = value;
        return true;
    }
};
bool check(Reading& r) {
    try { if (r.poll()) return true; } catch (...) {}
    std::cout << "END " << r.id << "\n";
    return false;
}
void listen() {
    std::map<unsigned, Reading> active;
    string line;
    while (std::getline(std::cin, line) && line.size() < 1600) {
        std::istringstream stream(line);
        string op;
        unsigned id;
        stream >> op;
        if (op == "BEGIN" && stream >> id && active.size() < 8) {
            Reading r;
            uintptr_t window = 0, control = 0;
            string raw;
            stream >> window >> r.pid >> control >> raw >> r.initiallyEmpty;
            r.hwnd = reinterpret_cast<HWND>(window);
            r.focus = reinterpret_cast<HWND>(control);
            r.sent = r.last = decode(raw);
            r.id = id;
            if (!valid(r.sent) || !window || !control || !r.pid) std::cout << "END " << id << "\n";
            else if (check(r)) active[id] = std::move(r);
        } else if (op == "DROP" && stream >> id) {
            active.erase(id);
        } else if (op == "POLL") {
            for (auto i = active.begin(); i != active.end();)
                if (check(i->second)) ++i; else i = active.erase(i);
        } else if (op == "EXIT") break;
        std::cout << "OK" << std::endl;
    }
}
}
int WINAPI WinMain(HINSTANCE, HINSTANCE, LPSTR, int) {
    if (GetFileType(GetStdHandle(STD_INPUT_HANDLE)) != FILE_TYPE_PIPE ||
        GetFileType(GetStdHandle(STD_OUTPUT_HANDLE)) != FILE_TYPE_PIPE) return 1;
    if (FAILED(CoInitializeEx(nullptr, COINIT_MULTITHREADED))) return 2;
    if (SUCCEEDED(CoCreateInstance(__uuidof(CUIAutomation8), nullptr,
        CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&uia)))) listen();
    uia.Reset();
    CoUninitialize();
    return 0;
}
