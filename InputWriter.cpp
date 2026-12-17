// One foreground dictation destination per process. No clipboard, window activation, hooks,
// document traversal or text on the command line. Replies are status codes only.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <wincrypt.h>
#include <oleauto.h>
#include <uiautomation.h>
#include <wrl/client.h>
#include <algorithm>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>
using Microsoft::WRL::ComPtr;
using std::wstring;
using std::string;
using Element = ComPtr<IUIAutomationElement>;
using Range = ComPtr<IUIAutomationTextRange>;
using Pattern = ComPtr<IUIAutomationTextPattern>;

namespace {
constexpr size_t cap = 4096;
ComPtr<IUIAutomation> uia;

bool decode(const string& raw, wstring& result) {
    if (raw == "-") return true;
    BYTE bytes[cap * 3]{};
    DWORD size = sizeof bytes;
    if (raw.empty() || !CryptStringToBinaryA(raw.data(), DWORD(raw.size()), CRYPT_STRING_BASE64,
                                             bytes, &size, nullptr, nullptr)) return false;
    wchar_t wide[cap]{};
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, (char*)bytes, size, wide, int(cap));
    if (!n) return false;
    result.assign(wide, n);
    for (auto c : result) if (c < 32 || c == 127) return false;
    return true;
}
bool nativeClass(HWND hwnd) {
    wchar_t cls[160]{};
    if (!GetClassNameW(hwnd, cls, 160)) return false;
    auto str = cls;
    if (!_wcsnicmp(str, L"WindowsForms10.", 15)) str += 15;
    return !_wcsicmp(str,L"Edit") || !_wcsnicmp(str,L"Edit.",5) ||
           !_wcsnicmp(str,L"RichEdit",8);
}
bool query(HWND hwnd, UINT message, WPARAM w, LPARAM l, DWORD_PTR& result) {
    return SendMessageTimeoutW(hwnd, message, w, l, SMTO_ABORTIFHUNG | SMTO_BLOCK |
                               SMTO_ERRORONEXIT, 95, &result) != 0;
}
struct Cursor {
    DWORD lo = 0, hi = 0;
    DWORD_PTR length = 0;
    bool get(HWND hwnd) {
        DWORD_PTR unused = 0;
        return query(hwnd, WM_GETTEXTLENGTH, 0, 0, length)
            && query(hwnd, EM_GETSEL, reinterpret_cast<WPARAM>(&lo), reinterpret_cast<LPARAM>(&hi), unused)
            && lo <= hi && hi <= length;
    }
    bool matches(HWND hwnd) const {
        Cursor now;
        return now.get(hwnd) && lo == now.lo && hi == now.hi && length == now.length;
    }
};

Range selection(const Pattern& pattern) {
    ComPtr<IUIAutomationTextRangeArray> a;
    Range part;
    int n = 0;
    if (!pattern || FAILED(pattern->GetSelection(&a)) || !a ||
        FAILED(a->get_Length(&n)) || n != 1 || FAILED(a->GetElement(0,&part))) return {};
    return part;
}
bool collapsed(const Range& r) {
    int diff = 1;
    return r && SUCCEEDED(r->CompareEndpoints(TextPatternRangeEndpoint_Start, r.Get(),
                                             TextPatternRangeEndpoint_End, &diff)) && diff == 0;
}
bool sameSelection(const Range& a, const Range& b) {
    if (!a || !b) return false;
    int start=1,end=1;
    return SUCCEEDED(a->CompareEndpoints(TextPatternRangeEndpoint_Start,b.Get(),
                                         TextPatternRangeEndpoint_Start,&start)) && !start &&
           SUCCEEDED(a->CompareEndpoints(TextPatternRangeEndpoint_End,b.Get(),
                                         TextPatternRangeEndpoint_End,&end)) && !end;
}
bool textIs(const Range& r, const wstring& expected) {
    BSTR data = nullptr;
    if (!r || FAILED(r->GetText(int(expected.size()+1),&data)) || !data) return false;
    bool ok = SysStringLen(data) == expected.size() && expected.compare(0,expected.size(),data,expected.size()) == 0;
    SysFreeString(data);
    return ok;
}
bool readonlyRange(const Range& range) {
    VARIANT value{};
    bool locked = range && SUCCEEDED(range->GetAttributeValue(UIA_IsReadOnlyAttributeId,&value)) &&
                  value.vt == VT_BOOL && value.boolVal;
    VariantClear(&value);
    return locked;
}
// Fetch only the expected dictated suffix immediately before a collapsed caret.
// Providers can count supplementary characters as either one or two text units.
Range before(const Range& caret, const wstring& text) {
    if (!collapsed(caret) || text.empty()) return {};
    int units = int(text.size());
    int chars = units - int(std::count_if(text.begin(),text.end(),
                              [](wchar_t x){ return x >= 0xdc00 && x <= 0xdfff; }));
    for (int count : {chars,units}) {
        Range span;
        int moved = 0;
        if (SUCCEEDED(caret->Clone(&span)) && span &&
            SUCCEEDED(span->MoveEndpointByUnit(TextPatternRangeEndpoint_Start,
                              TextUnit_Character,-count,&moved)) && moved == -count &&
            textIs(span,text)) return span;
        if (chars == units) break;
    }
    return {};
}
bool desktopOpen() {
#ifdef TINGYU_INPUT_FIXTURE
    wchar_t name[96]{};
    return GetUserObjectInformationW(GetThreadDesktop(GetCurrentThreadId()),UOI_NAME,
        name,sizeof name,nullptr) && wstring(name).rfind(L"TingYuFixture_",0)==0;
#else
    HDESK active = OpenInputDesktop(0,FALSE,DESKTOP_SWITCHDESKTOP);
    if (!active) return false;
    wchar_t name[128]{}, current[128]{};
    bool ok = GetUserObjectInformationW(active,UOI_NAME,name,sizeof name,nullptr) &&
              GetUserObjectInformationW(GetThreadDesktop(GetCurrentThreadId()),UOI_NAME,
                                        current,sizeof current,nullptr) && !wcscmp(name,current);
    CloseDesktop(active);
    return ok;
#endif
}
DWORD activity() {
#ifdef TINGYU_INPUT_FIXTURE
    // GetLastInputInfo belongs to the interactive session, not the test desktop.
    return 0;
#else
    LASTINPUTINFO last{sizeof last};
    return GetLastInputInfo(&last) ? last.dwTime : 0;
#endif
}
struct Destination {
    HWND window = nullptr, control = nullptr;
    DWORD pid = 0, thread = 0, editPid = 0, editThread = 0;
    bool native = false, reversible = false, selected = false, started = false;
    bool initiallyEmpty = false;
    Cursor cursor;
    Pattern pattern;
    Range anchor;
    Element owner;
    // Only the app's own text can be compared using the legacy WM_GETTEXT path.
    wstring owned;
    bool alive() const {
        DWORD root = 0, child = 0;
        return window && control && pid && thread && editPid && editThread && desktopOpen() &&
               GetWindowThreadProcessId(window,&root) == thread && root == pid &&
               GetWindowThreadProcessId(control,&child) == editThread && child == editPid &&
               GetAncestor(control,GA_ROOT) == window && IsWindowEnabled(window) &&
               IsWindowEnabled(control) && IsWindowVisible(control);
    }
    bool foreground() const {
        if (IsIconic(window)) return false;
#ifndef TINGYU_INPUT_FIXTURE
        if (GetForegroundWindow()!=window) return false;
#endif
        GUITHREADINFO g{sizeof g};
        return GetGUIThreadInfo(thread,&g) && !(g.flags & 0x1e) && g.hwndFocus==control;
    }
    bool writable() const {
        DWORD_PTR hidden = 0;
        return nativeClass(control) && !(GetWindowLongW(control,GWL_STYLE) & (ES_PASSWORD | ES_READONLY))
            && query(control,EM_GETPASSWORDCHAR,0,0,hidden) && !hidden;
    }
    bool editor(Element& el) const {
        if (!uia || !foreground()) return false;
#ifdef TINGYU_INPUT_FIXTURE
        if (nativeClass(control)) {
            if (FAILED(uia->ElementFromHandle(control,&el)) || !el) return false;
        } else {
            // A private test desktop has no system-wide focused element. Search
            // only inside the synthetic fixture's own root for its focus flag.
            Element root;
            ComPtr<IUIAutomationCondition> condition;
            VARIANT v{};
            v.vt = VT_BOOL;
            v.boolVal = VARIANT_TRUE;
            if (FAILED(uia->ElementFromHandle(window,&root)) || !root ||
                FAILED(uia->CreatePropertyCondition(UIA_HasKeyboardFocusPropertyId,v,&condition)) ||
                !condition || FAILED(root->FindFirst(TreeScope_Subtree,condition.Get(),&el)) || !el)
                return false;
        }
#else
        if (FAILED(uia->GetFocusedElement(&el)) || !el) return false;
        BOOL focused = FALSE;
        if (FAILED(el->get_CurrentHasKeyboardFocus(&focused)) || !focused) return false;
#endif
        BOOL same = FALSE, enabled = FALSE;
        CONTROLTYPEID type = 0;
        int process = 0;
        if (FAILED(el->get_CurrentProcessId(&process)) ||
            (DWORD(process)!=editPid && DWORD(process)!=pid) ||
            FAILED(el->get_CurrentIsEnabled(&enabled)) || !enabled ||
            FAILED(el->get_CurrentControlType(&type))) return false;
        if (owner && (FAILED(uia->CompareElements(owner.Get(),el.Get(),&same)) || !same)) return false;
        VARIANT secure{};
        HRESULT hr=el->GetCurrentPropertyValueEx(UIA_IsPasswordPropertyId,TRUE,&secure);
        bool ok=SUCCEEDED(hr) && secure.vt==VT_BOOL && secure.boolVal==VARIANT_FALSE;
        VariantClear(&secure);
        if (!ok) return false;
        ComPtr<IUIAutomationValuePattern> value;
        if (SUCCEEDED(el->GetCurrentPatternAs(UIA_ValuePatternId,IID_PPV_ARGS(&value))) && value) {
            BOOL locked=TRUE;
            if (FAILED(value->get_CurrentIsReadOnly(&locked)) || locked) return false;
        }
        // A shared browser host HWND alone is never evidence of an editable field.
        GUITHREADINFO g{sizeof g};
        return type==UIA_EditControlTypeId || type==UIA_DocumentControlTypeId ||
               type==UIA_ComboBoxControlTypeId || value ||
               (GetGUIThreadInfo(thread,&g) && g.hwndCaret==control);
    }
    string bind(std::istringstream& in) {
        uintptr_t root=0, child=0;
        int direct=0;
        DWORD initial=0;
        if (!(in >> root >> pid >> child >> thread >> editPid >> editThread >> direct
                 >> cursor.lo >> cursor.hi >> cursor.length >> initial)) return "STOP INVALID";
        window=reinterpret_cast<HWND>(root);
        control=reinterpret_cast<HWND>(child);
        if (!alive()) return "STOP CLOSED";
        if (!foreground()) return "STOP FOCUS";
        native = direct==1;
#ifndef TINGYU_INPUT_FIXTURE
        if (native!=nativeClass(control)) return "STOP UNSAFE";
#endif
        if (native) {
            if (!writable() || !cursor.matches(control)) return "STOP CHANGED";
            selected = cursor.lo != cursor.hi;
            initiallyEmpty = cursor.length==0;
            if (!initiallyEmpty && uia) {
                Element field;
                if (SUCCEEDED(uia->ElementFromHandle(control,&field)) && field)
                    field->GetCurrentPatternAs(UIA_TextPatternId,IID_PPV_ARGS(&pattern));
            }
            reversible=initiallyEmpty || bool(selection(pattern));
        } else {
            Element focused;
            // Chromium can expose its accessibility tree lazily on the first
            // UIA query. Allow it to initialize, but never chase a new focus.
            for (int retry=0; ;++retry) {
                if (!foreground() || activity()!=initial)
                    return "STOP FOCUS";
                focused.Reset();
                if (editor(focused)) break;
                if (retry>=18) return "STOP UNSAFE";
                Sleep(30);
            }
            if (activity()!=initial) return "STOP FOCUS";
            owner=focused;
            owner->GetCurrentPatternAs(UIA_TextPatternId,IID_PPV_ARGS(&pattern));
            anchor=selection(pattern);
            if (readonlyRange(anchor) || !foreground()) return "STOP UNSAFE";
            reversible=bool(anchor);
            selected=anchor && !collapsed(anchor);
        }
        if (!foreground()) return "STOP FOCUS";
        return string("READY ")+(native ? (reversible ? "EDIT":"PLAIN") :
                                  (reversible ? "RANGE":"STABLE"))+(selected ? " SELECTED":"");
    }
    bool sameOwned() const {
        if (!initiallyEmpty || owned.size()!=cursor.length || owned.size()>cap) return false;
        if (owned.empty()) return true;
        std::vector<wchar_t> buf(owned.size()+1);
        DWORD_PTR n=0;
        return query(control,WM_GETTEXT,buf.size(),reinterpret_cast<LPARAM>(buf.data()),n) &&
               n==owned.size() && owned.compare(0,n,buf.data(),n)==0;
    }
    string writeNative(size_t erase, const wstring& check, const wstring& add) {
        if (!writable() || !cursor.matches(control) || erase>cursor.lo ||
            (erase && (!reversible || cursor.lo!=cursor.hi))) return "STOP CHANGED";
        if (started && reversible && !check.empty()) {
            if (initiallyEmpty) {
                if (!sameOwned() || check.size()>owned.size() ||
                    owned.compare(owned.size()-check.size(),check.size(),check)!=0) return "STOP CHANGED";
            } else if (!before(selection(pattern),check)) return "STOP CHANGED";
        }
        if (!erase && add.empty()) return "OK";
        if (!alive() || !writable() || !cursor.matches(control)) return "STOP CHANGED";
        DWORD_PTR unused=0;
        Cursor span=cursor;
        if (erase) {
            span.lo -= DWORD(erase);
            if (!foreground()) return "STOP FOCUS";
            if (!query(control,EM_SETSEL,span.lo,span.hi,unused) || !span.matches(control))
                return "STOP CHANGED";
        }
        // Unlike keyboard input, edit messages can reach an unfocused HWND.
        // Selection and verification above can themselves trigger focus changes.
        if (!foreground()) return "STOP FOCUS";
        if (!query(control,EM_REPLACESEL,TRUE,reinterpret_cast<LPARAM>(add.c_str()),unused))
            return "STOP REFUSED";
        cursor.length=span.length-(span.hi-span.lo)+add.size();
        cursor.hi=cursor.lo=span.lo+DWORD(add.size());
        if (!cursor.matches(control)) return "STOP REFUSED";
        if (initiallyEmpty) {
            owned.resize(owned.size()-erase);
            owned+=add;
            if (owned.size() > cap) {
                // Continue with a bounded range after long dictation.
                Element el;
                if (!uia || FAILED(uia->ElementFromHandle(control,&el)) || !el ||
                    FAILED(el->GetCurrentPatternAs(UIA_TextPatternId,IID_PPV_ARGS(&pattern))) ||
                    !selection(pattern)) return "STOP REFUSED";
                initiallyEmpty=false;
                owned.clear();
            } else if (!sameOwned()) return "STOP REFUSED";
        }
        started=true;
        return "OK";
    }
    bool keyBatch(const wstring& text) const {
#ifdef TINGYU_INPUT_FIXTURE
        // Fixture binaries cannot synthesize input on the interactive desktop.
        DWORD_PTR result=0;
        if (!nativeClass(control)) {
            if (text.empty()) return PostMessageW(control,WM_CHAR,8,1)!=0;
            for (wchar_t c : text) if (!PostMessageW(control,WM_CHAR,c,1)) return false;
            return true;
        }
        return query(control,EM_REPLACESEL,TRUE,reinterpret_cast<LPARAM>(text.c_str()),result);
#else
        std::vector<INPUT> keys;
        auto push = [&](WORD vk, WORD unit, DWORD flags) {
            INPUT k{};
            k.type=INPUT_KEYBOARD;
            k.ki.wVk=vk;
            k.ki.wScan=unit;
            k.ki.dwFlags=flags;
            keys.push_back(k);
        };
        auto key = [&](WORD vk, bool up) {
            bool extended=vk==VK_LWIN || vk==VK_RWIN || vk==VK_RCONTROL || vk==VK_RMENU;
            push(vk,0,(extended ? KEYEVENTF_EXTENDEDKEY : 0) | (up ? KEYEVENTF_KEYUP : 0));
        };
        std::vector<WORD> held;
        bool mask=false;
        for (int vk : {VK_LCONTROL,VK_RCONTROL,VK_LSHIFT,VK_RSHIFT,VK_LMENU,VK_RMENU,VK_LWIN,VK_RWIN}) {
            if (!(GetAsyncKeyState(vk)&0x8000)) continue;
            held.push_back(WORD(vk));
            if (vk==VK_LWIN || vk==VK_RWIN || vk==VK_LMENU || vk==VK_RMENU) mask=true;
        }
        if (mask) { key(0xe8,false); key(0xe8,true); }
        for (auto it=held.rbegin();it!=held.rend();++it) key(*it,true);
        if (text.empty()) {
            // Only reachable after the exact selected draft has been verified.
            key(VK_BACK,false); key(VK_BACK,true);
        }
        for (wchar_t c : text) {
            push(0,c,KEYEVENTF_UNICODE);
            push(0,c,KEYEVENTF_UNICODE | KEYEVENTF_KEYUP);
        }
        for (auto vk : held) key(vk,false);
        if (mask) { key(0xe8,false); key(0xe8,true); }
        return foreground() && SendInput(UINT(keys.size()),keys.data(),sizeof(INPUT))==keys.size();
#endif
    }
    bool waitSelected(const Range& span, const wstring& previous) {
        ULONGLONG end=GetTickCount64()+3200;
        for (int attempt=0;GetTickCount64()<end;++attempt) {
            if (!foreground()) return false;
            if (attempt==3 || attempt==10 || (attempt>10 && attempt%5==0)) {
                Element current;
                Pattern fresh;
                if (!editor(current)) return false;
                if (SUCCEEDED(current->GetCurrentPatternAs(UIA_TextPatternId,IID_PPV_ARGS(&fresh))) && fresh)
                    pattern=fresh;
            }
            Range actual=selection(pattern);
            if (sameSelection(span,actual) && textIs(actual,previous)) return true;
            Sleep(attempt<4 ? 8 : (attempt<12 ? 25 : 65));
        }
        return false;
    }
    bool received(const wstring& expected) {
        // An asynchronous provider may not expose the new caret immediately.
        // Wait for its acknowledgement, never send the edit a second time.
        ULONGLONG end=GetTickCount64()+2050;
        for (int attempt=0;GetTickCount64()<end;++attempt) {
            if (!foreground()) return false;
            Range actual=selection(pattern);
            if (collapsed(actual) && (expected.empty() || before(actual,expected))) {
                Element current;
                if (!editor(current)) return false;
                anchor=actual;
                return true;
            }
            Sleep(attempt<4 ? 8 : (attempt<12 ? 25 : 65));
        }
        return false;
    }
    string focusedWrite(size_t erase, const wstring& check, const wstring& add) {
        Element field;
        if (!editor(field)) return "STOP FOCUS";
        Range caret=selection(pattern);
        if (readonlyRange(caret) || (reversible && !caret)) return "STOP UNSAFE";
        if (anchor && !sameSelection(anchor,caret)) return started ? "STOP CHANGED" : "STOP INITIAL";
        if (started && reversible && (!collapsed(caret) ||
            (!check.empty() && !before(caret,check)))) return "STOP CHANGED";
        if (!erase && add.empty()) return "OK";
        Range span;
        if (erase) {
            if (!started || !reversible) return "STOP CHANGED";
            wstring previous=check.substr(check.size()-erase);
            span=before(caret,previous);
            if (!span || !foreground()) return "STOP SELECT";
            // Selection can be delayed even after a successful return. Do not
            // retry with additional keystrokes that could select unrelated text.
            if (FAILED(span->Select()) || !waitSelected(span,previous)) return "STOP SELECT";
        }
        Element fresh;
        if (!alive() || !editor(fresh)) return "STOP FOCUS";
        if (reversible) {
            Range actual=selection(pattern);
            if (!sameSelection(erase ? span : caret,actual) ||
                (erase && !textIs(actual,check.substr(check.size()-erase)))) return "STOP VERIFY";
        }
        if (!keyBatch(add)) return "STOP REFUSED";
        if (reversible) {
            wstring expected=check.substr(0,check.size()-erase)+add;
            size_t pos=expected.size()>48 ? expected.size()-48 : 0;
            if (pos && expected[pos]>=0xdc00 && expected[pos]<=0xdfff) --pos;
            if (!received(expected.substr(pos))) return "STOP REFUSED";
        }
        started=true;
        return "OK";
    }
    string probe(std::istringstream& in) const {
        Element current;
        if (!alive()) return "STOP CLOSED";
        DWORD stamp=0;
        bool joining=bool(in>>stamp);
        if (native || (joining && activity()!=stamp) || !editor(current) ||
            (joining && activity()!=stamp)) return "STOP FOCUS";
        if (joining && anchor && !sameSelection(anchor,selection(pattern))) return "STOP CHANGED";
        return "SAME";
    }
    string apply(std::istringstream& in) {
        size_t erase=0;
        wstring check,add;
        string expected,value;
        if (!(in >> erase >> expected >> value) || !decode(expected,check) || !decode(value,add) ||
            erase>check.size() || (erase && !started)) return "STOP INVALID";
        if (!alive()) return "STOP CLOSED";
        if (!foreground()) return "STOP FOCUS";
        return native ? writeNative(erase,check,add) : focusedWrite(erase,check,add);
    }
};

void run() {
    Destination dest;
    bool bound=false;
    string line;
    while (std::getline(std::cin,line) && line.size()<34000) {
        std::istringstream in(line);
        string op,reply="STOP INVALID";
        in >> op;
        if (op=="EXIT") return;
        if (op=="BIND" && !bound) {
            reply=dest.bind(in);
            bound=true;
        } else if (op=="WRITE" && bound) {
            reply=dest.apply(in);
        } else if (op=="CHECK" && bound) {
            reply=dest.probe(in);
        }
        std::cout << reply << std::endl;
        if (reply.rfind("STOP ",0)==0) return;
    }
}
} // namespace

int WINAPI WinMain(HINSTANCE,HINSTANCE,LPSTR,int) {
    if (GetFileType(GetStdHandle(STD_INPUT_HANDLE))!=FILE_TYPE_PIPE ||
        GetFileType(GetStdHandle(STD_OUTPUT_HANDLE))!=FILE_TYPE_PIPE || !desktopOpen()) return 1;
    if (FAILED(CoInitializeEx(nullptr,COINIT_MULTITHREADED))) return 2;
    CoCreateInstance(__uuidof(CUIAutomation8),nullptr,CLSCTX_INPROC_SERVER,IID_PPV_ARGS(&uia));
    try { run(); }
    catch (...) { std::cout << "STOP REFUSED" << std::endl; }
    uia.Reset();
    CoUninitialize();
    return 0;
}
