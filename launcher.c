/* dbg.exe — Harness Bench Agent 启动器（Windows）
 *
 * 为什么需要它：Runner 调用 dbg.bat 时 Windows 会把 .bat 交给 cmd.exe 执行，
 * cmd 会把题目中的 | & ( ) " ^ % 等字符当作命令语法解析，导致题目被截断
 * 甚至 Agent 根本不被启动（exit 255）。本启动器是原生 exe，CreateProcess
 * 直接把原始命令行交给它，由 MSVCRT 按标准规则解析参数（只有引号和空格
 * 特殊），题目内容原样保存在 argv 里，再转交给 python dbg.py。
 *
 * 编译（UTF-8 输出）：gcc -O2 -o dbg.exe launcher.c
 * 运行方式与 dbg.bat 相同：dbg.exe --baseurl <url> --key <key> prompt "<题目>"
 */
#define _WIN32_WINNT 0x0601
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* 按 MSVCRT 规则给参数加引号（含空格/引号时） */
static void quote_arg(const char *src, char *dst, size_t cap) {
    int need = (strpbrk(src, " \t\"") != NULL);
    size_t pos = 0;
    if (need) dst[pos++] = '"';
    for (const char *p = src; *p && pos + 3 < cap; p++) {
        if (*p == '"') {
            dst[pos++] = '\\';
        }
        dst[pos++] = *p;
    }
    if (need) dst[pos++] = '"';
    dst[pos] = 0;
}

int main(int argc, char **argv) {
    char exe_dir[MAX_PATH];
    char script[MAX_PATH];
    char py[MAX_PATH];

    /* 定位本 exe 所在目录 */
    GetModuleFileNameA(NULL, exe_dir, MAX_PATH);
    char *slash = strrchr(exe_dir, '\\');
    if (slash) *slash = 0;

    snprintf(script, MAX_PATH, "%s\\dbg.py", exe_dir);
    snprintf(py, MAX_PATH, "python");

    /* 构造 python 命令行：python "<dir>\dbg.py" <原样参数...> */
    char cmdline[65536];
    size_t pos = 0;
    pos += (size_t)snprintf(cmdline + pos, sizeof(cmdline) - pos, "%s ", py);
    char quoted[MAX_PATH * 2];
    quote_arg(script, quoted, sizeof(quoted));
    pos += (size_t)snprintf(cmdline + pos, sizeof(cmdline) - pos, "%s", quoted);
    for (int i = 1; i < argc && pos + 4 < sizeof(cmdline); i++) {
        char q[65536];
        quote_arg(argv[i], q, sizeof(q));
        int n = snprintf(cmdline + pos, sizeof(cmdline) - pos, " %s", q);
        if (n < 0) break;
        pos += (size_t)n;
    }

    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    memset(&pi, 0, sizeof(pi));
    si.cb = sizeof(si);

    /* 继承 Runner 的环境（代理/CA）与标准流 */
    if (!CreateProcessA(NULL, cmdline, NULL, NULL, TRUE, 0, NULL, exe_dir,
                        &si, &pi)) {
        fprintf(stderr, "failed to launch python: %lu\n", GetLastError());
        return 2;
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int)code;
}
