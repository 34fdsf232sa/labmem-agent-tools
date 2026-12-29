#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <ctime>
#include <deque>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace {

using create_agent_t = void* (*)(std::string);
using int_agent_t = int (*)(void*);
using bool_agent_t = bool (*)(void*);
using str_agent_t = std::string (*)(void*);
using set_str_t = int (*)(void*, std::string);
using set_cert_t = int (*)(void*, std::string, std::string);
using queue_fn_t = std::function<void(std::function<void()>)>;
using set_queue_t = int (*)(void*, queue_fn_t);
using on_message_t = std::function<void(std::string, std::string)>;
using set_on_message_t = int (*)(void*, on_message_t);
using on_server_t = std::function<void(int, int)>;
using set_on_server_t = int (*)(void*, on_server_t);
using on_sub_fail_t = std::function<void(std::string)>;
using set_on_sub_fail_t = int (*)(void*, on_sub_fail_t);
using subscribe_list_t = int (*)(void*, std::vector<std::string>);
using send_message_t = int (*)(void*, std::string, std::string, int, int);
using set_headers_t = int (*)(void*, std::map<std::string, std::string>);

template <class T>
T resolve(HMODULE module, const char* name) {
    return reinterpret_cast<T>(GetProcAddress(module, name));
}

std::string utf8(const std::wstring& value) {
    if (value.empty()) return {};
    int size = WideCharToMultiByte(CP_UTF8, 0, value.data(), (int)value.size(), nullptr, 0, nullptr, nullptr);
    if (size <= 0) return {};
    std::string out(size, '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(), (int)value.size(), out.data(), size, nullptr, nullptr);
    return out;
}

std::wstring wide(const std::string& value) {
    if (value.empty()) return {};
    int size = MultiByteToWideChar(CP_UTF8, 0, value.data(), (int)value.size(), nullptr, 0);
    if (size <= 0) return {};
    std::wstring out(size, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, value.data(), (int)value.size(), out.data(), size);
    return out;
}

std::string env_var(const wchar_t* name) {
    wchar_t buf[32768];
    DWORD n = GetEnvironmentVariableW(name, buf, 32768);
    return n ? utf8(std::wstring(buf, n)) : std::string();
}

bool dir_exists(const std::string& path) {
    if (path.empty()) return false;
    DWORD attr = GetFileAttributesW(wide(path).c_str());
    return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY);
}

bool file_exists(const std::string& path) {
    if (path.empty()) return false;
    DWORD attr = GetFileAttributesW(wide(path).c_str());
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

std::string now_iso() {
    SYSTEMTIME t{};
    GetLocalTime(&t);
    char buf[32]{};
    snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d:%02d", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond);
    return buf;
}

std::string json_escape(const std::string& s) {
    std::string out = "\"";
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char hex[8];
                    snprintf(hex, sizeof(hex), "\\u%04x", c);
                    out += hex;
                } else {
                    out += (char)c;
                }
        }
    }
    return out + "\"";
}

std::vector<std::string> split_csv(const std::string& input) {
    std::vector<std::string> out;
    std::stringstream ss(input);
    std::string item;
    while (std::getline(ss, item, ',')) {
        size_t a = item.find_first_not_of(" \t\r\n");
        if (a == std::string::npos) continue;
        size_t b = item.find_last_not_of(" \t\r\n");
        std::string clean = item.substr(a, b - a + 1);
        if (!clean.empty()) out.push_back(clean);
    }
    return out;
}

std::string read_text_file(const std::string& path) {
    std::ifstream in(wide(path), std::ios::binary);
    if (!in) return {};
    std::ostringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

std::string extract_conf_string(const std::string& text, const std::string& key) {
    std::string needle = "\"" + key + "\"";
    size_t pos = text.find(needle);
    if (pos == std::string::npos) return {};
    pos = text.find(':', pos + needle.size());
    if (pos == std::string::npos) return {};
    size_t q1 = text.find('"', pos + 1);
    if (q1 == std::string::npos) return {};
    size_t q2 = text.find('"', q1 + 1);
    if (q2 == std::string::npos) return {};
    return text.substr(q1 + 1, q2 - q1 - 1);
}

std::string compact_json_line(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    bool in_str = false;
    bool esc = false;
    for (unsigned char c : s) {
        if (in_str) {
            if (c == '\r' || c == '\n') continue;
            out += (char)c;
            if (esc) {
                esc = false;
            } else if (c == '\\') {
                esc = true;
            } else if (c == '"') {
                in_str = false;
            }
        } else {
            if (c == '\r' || c == '\n') continue;
            out += (char)c;
            if (c == '"') in_str = true;
        }
    }
    return out;
}

std::mutex g_out_mutex;
void emit_line(const std::string& line) {
    std::lock_guard<std::mutex> lock(g_out_mutex);
    fwrite(line.data(), 1, line.size(), stdout);
    fwrite("\n", 1, 1, stdout);
    fflush(stdout);
}

void emit_status(bool logged_in, bool connected, bool subscribed, const std::vector<std::string>& devs, const std::string& detail = "") {
    std::ostringstream os;
    os << "{\"event\":\"status\",\"logged_in\":" << (logged_in ? "true" : "false")
       << ",\"connected\":" << (connected ? "true" : "false")
       << ",\"subscribed\":" << (subscribed ? "true" : "false")
       << ",\"dev_ids\":[";
    for (size_t i = 0; i < devs.size(); ++i) {
        if (i) os << ',';
        os << json_escape(devs[i]);
    }
    os << "],\"detail\":" << json_escape(detail)
       << ",\"ts\":" << json_escape(now_iso()) << "}";
    emit_line(os.str());
}

struct Options {
    std::string data_dir;
    std::string plugin_dir;
    std::string cert_dir;
    std::string country = "CN";
    std::vector<std::string> dev_ids;
    int pushall_interval_s = 30;
    bool once = false;
};

Options parse_args(int argc, wchar_t** argv) {
    Options opt;
    for (int i = 1; i < argc; ++i) {
        std::string arg = utf8(argv[i]);
        auto next_val = [&]() -> std::string {
            return (i + 1 < argc) ? utf8(argv[++i]) : std::string();
        };
        if (arg == "--data-dir") opt.data_dir = next_val();
        else if (arg == "--plugin-dir") opt.plugin_dir = next_val();
        else if (arg == "--cert-dir") opt.cert_dir = next_val();
        else if (arg == "--country") opt.country = next_val();
        else if (arg == "--dev-ids") {
            for (const auto& d : split_csv(next_val())) opt.dev_ids.push_back(d);
        } else if (arg == "--pushall-interval") {
            try { opt.pushall_interval_s = std::max(10, std::stoi(next_val())); } catch (...) {}
        } else if (arg == "--once") {
            opt.once = true;
        }
    }
    if (opt.data_dir.empty()) {
        std::string appdata = env_var(L"APPDATA");
        if (!appdata.empty()) opt.data_dir = appdata + "\\BambuStudio";
    }
    if (opt.plugin_dir.empty() && !opt.data_dir.empty()) {
        opt.plugin_dir = opt.data_dir + "\\plugins";
    }
    if (opt.cert_dir.empty()) {
        std::string candidates[] = {
            env_var(L"ProgramFiles") + "\\Bambu Studio\\resources\\cert",
            "D:\\Bambu Studio\\resources\\cert",
            "C:\\Program Files\\Bambu Studio\\resources\\cert",
        };
        for (const auto& c : candidates) {
            if (file_exists(c + "\\slicer_base64.cer")) {
                opt.cert_dir = c;
                break;
            }
        }
    }
    return opt;
}

}  // namespace

// Read-only multi-printer telemetry collector using Bambu Studio's bambu_networking.dll.
// Never sends print control / pause / stop / gcode commands — only pushall status queries.
int wmain(int argc, wchar_t** argv) {
    SetConsoleOutputCP(CP_UTF8);
    Options opt = parse_args(argc, argv);
    if (!file_exists(opt.plugin_dir + "\\bambu_networking.dll")) {
        emit_status(false, false, false, opt.dev_ids, "bambu_networking_dll_not_found");
        return 2;
    }

    SetDllDirectoryW(wide(opt.plugin_dir).c_str());
    HMODULE mod = LoadLibraryW(wide(opt.plugin_dir + "\\bambu_networking.dll").c_str());
    if (!mod) {
        emit_status(false, false, false, opt.dev_ids, "load_library_failed");
        return 2;
    }

    auto create_agent = resolve<create_agent_t>(mod, "bambu_network_create_agent");
    auto set_config_dir = resolve<set_str_t>(mod, "bambu_network_set_config_dir");
    auto init_log = resolve<int_agent_t>(mod, "bambu_network_init_log");
    auto set_cert_file = resolve<set_cert_t>(mod, "bambu_network_set_cert_file");
    auto set_country_code = resolve<set_str_t>(mod, "bambu_network_set_country_code");
    auto start = resolve<int_agent_t>(mod, "bambu_network_start");
    auto set_queue = resolve<set_queue_t>(mod, "bambu_network_set_queue_on_main_fn");
    auto set_on_message = resolve<set_on_message_t>(mod, "bambu_network_set_on_message_fn");
    auto set_on_server = resolve<set_on_server_t>(mod, "bambu_network_set_on_server_connected_fn");
    auto set_on_sub_fail = resolve<set_on_sub_fail_t>(mod, "bambu_network_set_on_subscribe_failure_fn");
    auto start_subscribe = resolve<set_str_t>(mod, "bambu_network_start_subscribe");
    auto add_subscribe = resolve<subscribe_list_t>(mod, "bambu_network_add_subscribe");
    auto is_user_login = resolve<bool_agent_t>(mod, "bambu_network_is_user_login");
    auto connect_server = resolve<int_agent_t>(mod, "bambu_network_connect_server");
    auto is_server_connected = resolve<bool_agent_t>(mod, "bambu_network_is_server_connected");
    auto refresh_conn = resolve<int_agent_t>(mod, "bambu_network_refresh_connection");
    auto get_selected = resolve<str_agent_t>(mod, "bambu_network_get_user_selected_machine");
    auto send_message = resolve<send_message_t>(mod, "bambu_network_send_message");
    auto set_extra_hdr = resolve<set_headers_t>(mod, "bambu_network_set_extra_http_header");

    if (!create_agent || !set_config_dir || !init_log || !set_cert_file || !set_country_code ||
        !start || !set_queue || !set_on_message || !start_subscribe || !add_subscribe ||
        !is_user_login || !connect_server || !is_server_connected || !get_selected) {
        emit_status(false, false, false, opt.dev_ids, "exports_missing");
        return 3;
    }

    std::string conf_raw = read_text_file(opt.data_dir + "\\BambuStudio.conf");
    std::string cli_ver = extract_conf_string(conf_raw, "version");
    if (cli_ver.empty()) cli_ver = "02.08.02.60";

    void* agent = create_agent(opt.data_dir);
    if (!agent) {
        emit_status(false, false, false, opt.dev_ids, "create_agent_failed");
        return 4;
    }
    set_config_dir(agent, opt.data_dir);
    init_log(agent);
    if (!opt.cert_dir.empty()) {
        set_cert_file(agent, opt.cert_dir, "slicer_base64.cer");
    }
    if (set_extra_hdr) {
        std::map<std::string, std::string> headers = {
            {"X-BBL-Client-Type", "slicer"},
            {"X-BBL-Client-Name", "BambuStudio"},
            {"X-BBL-Client-Version", cli_ver},
            {"X-BBL-OS-Type", "windows"},
            {"X-BBL-Language", "zh-CN"},
        };
        set_extra_hdr(agent, headers);
    }

    static std::mutex q_mtx;
    static std::condition_variable q_cv;
    static std::deque<std::function<void()>> q_tasks;
    static std::atomic<bool> stopping{false};
    std::thread worker([]() {
        while (!stopping) {
            std::function<void()> fn;
            {
                std::unique_lock<std::mutex> lock(q_mtx);
                q_cv.wait_for(lock, std::chrono::milliseconds(250), []() { return !q_tasks.empty() || stopping; });
                if (q_tasks.empty()) continue;
                fn = std::move(q_tasks.front());
                q_tasks.pop_front();
            }
            try { if (fn) fn(); } catch (...) {}
        }
    });
    worker.detach();

    set_queue(agent, [](std::function<void()> task) {
        if (!task) return;
        {
            std::lock_guard<std::mutex> lock(q_mtx);
            q_tasks.push_back(std::move(task));
        }
        q_cv.notify_one();
    });

    static std::mutex state_mtx;
    static bool server_ok = false;
    static bool sub_ok = false;

    set_on_message(agent, [](std::string dev_id, std::string msg) {
        size_t first = msg.find_first_not_of(" \t\r\n");
        if (first == std::string::npos || msg[first] != '{') return;
        std::string compact = compact_json_line(msg);
        if (compact.empty() || compact.front() != '{') return;
        std::ostringstream os;
        os << "{\"event\":\"mqtt\",\"dev_id\":" << json_escape(dev_id)
           << ",\"ts\":" << json_escape(now_iso())
           << ",\"raw\":" << compact << "}";
        emit_line(os.str());
    });

    if (set_on_server) {
        set_on_server(agent, [](int rc, int) {
            std::lock_guard<std::mutex> lock(state_mtx);
            server_ok = (rc == 0);
            if (!server_ok) sub_ok = false;
        });
    }
    if (set_on_sub_fail) {
        set_on_sub_fail(agent, [](std::string) {
            std::lock_guard<std::mutex> lock(state_mtx);
            sub_ok = false;
        });
    }

    set_country_code(agent, opt.country);
    start(agent);
    std::this_thread::sleep_for(std::chrono::seconds(2));

    bool logged_in = is_user_login(agent);
    if (!logged_in) {
        emit_status(false, false, false, opt.dev_ids, "not_logged_in");
        stopping = true;
        q_cv.notify_all();
        if (worker.joinable()) worker.join();
        return 5;
    }

    connect_server(agent);
    for (int i = 0; i < 40 && !is_server_connected(agent); ++i) {
        if (refresh_conn) refresh_conn(agent);
        std::this_thread::sleep_for(std::chrono::milliseconds(250));
    }
    if (!is_server_connected(agent)) {
        emit_status(true, false, false, opt.dev_ids, "server_connect_timeout");
        stopping = true;
        q_cv.notify_all();
        if (worker.joinable()) worker.join();
        return 6;
    }

    if (opt.dev_ids.empty()) {
        std::string selected = get_selected(agent);
        if (selected.empty()) selected = extract_conf_string(conf_raw, "user_last_selected_machine");
        if (!selected.empty()) opt.dev_ids.push_back(selected);
    }
    if (opt.dev_ids.empty()) {
        emit_status(true, true, false, opt.dev_ids, "no_device_ids");
        stopping = true;
        q_cv.notify_all();
        if (worker.joinable()) worker.join();
        return 7;
    }

    int rc1 = start_subscribe(agent, "app");
    int rc2 = add_subscribe(agent, opt.dev_ids);
    {
        std::lock_guard<std::mutex> lock(state_mtx);
        sub_ok = (rc2 == 0);
    }
    emit_status(true, true, (rc2 == 0), opt.dev_ids, "start_rc=" + std::to_string(rc1) + " add_rc=" + std::to_string(rc2));

    // Wait ~3s for MQTT subscription to settle before first pushall (per bambu_networking timing)
    auto sub_time = std::chrono::steady_clock::now();
    bool initial_pushall_done = false;
    auto last_pushall = sub_time;
    int loop_iter = 0;
    const int max_once_loops = 10;

    while (true) {
        if (!is_server_connected(agent)) {
            connect_server(agent);
            std::this_thread::sleep_for(std::chrono::seconds(2));
            if (is_server_connected(agent)) {
                start_subscribe(agent, "app");
                add_subscribe(agent, opt.dev_ids);
                sub_time = std::chrono::steady_clock::now();
                initial_pushall_done = false;
            }
        } else if (refresh_conn) {
            refresh_conn(agent);
        }

        auto now = std::chrono::steady_clock::now();
        bool due_initial = !initial_pushall_done && std::chrono::duration_cast<std::chrono::seconds>(now - sub_time).count() >= 3;
        bool due_periodic = initial_pushall_done && std::chrono::duration_cast<std::chrono::seconds>(now - last_pushall).count() >= opt.pushall_interval_s;
        if (send_message && (due_initial || due_periodic)) {
            int all_ok = 0;
            for (const auto& dev : opt.dev_ids) {
                send_message(agent, dev, "{\"pushing\":{\"command\":\"start\"}}", 0, 0);
                int prc = send_message(agent, dev, "{\"pushing\":{\"command\":\"pushall\",\"version\":1,\"push_target\":1,\"sequence_id\":\"20001\"}}", 0, 0);
                if (prc == 0) ++all_ok;
            }
            if (all_ok > 0) initial_pushall_done = true;
            last_pushall = now;
        }
        std::this_thread::sleep_for(std::chrono::seconds(1));
        if (opt.once && ++loop_iter >= max_once_loops) break;
    }

    stopping = true;
    q_cv.notify_all();
    fflush(stdout);
    // bambu_networking.dll spawns non-joinable worker threads whose TLS/global destructors fault on DLL unload;
    // flush telemetry output first and terminate the current read-only process cleanly on `--once` exit.
    Sleep(50);
    TerminateProcess(GetCurrentProcess(), 0);
    return 0;
}
