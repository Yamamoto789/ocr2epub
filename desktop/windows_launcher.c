/*
 * OCR2EPUB.exe: native launcher for the portable Windows x64 package.
 *
 * Runs, using absolute paths derived from this EXE's own location only:
 *   "<dir>\runtime\pythonw.exe" -B "<dir>\app\desktop_entry.py" [--self-test]
 * with <dir>\app as the working directory, waits for it and returns its exit
 * code. EXIT_LAUNCHER means the launcher itself failed. See windows_launcher.md.
 *
 * Build: zig cc -target x86_64-windows-gnu -municode -Wl,--subsystem,windows -O2 -s \
 *            windows_launcher.c -o OCR2EPUB.exe
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <stdarg.h>
#include <stdio.h>
#include <wchar.h>

#define APP_TITLE L"OCR2EPUB"
#define SELF_TEST_ARG L"--self-test"

#define MSG_ARGUMENT                                                         \
    L"不支援的參數，只接受 --self-test。\n"                                  \
    L"Unsupported argument. Only --self-test is accepted."
#define MSG_LOCATE                                                           \
    L"無法取得 OCR2EPUB.exe 的所在位置。\n"                                  \
    L"The location of OCR2EPUB.exe could not be determined."
#define MSG_TOO_LONG                                                         \
    L"資料夾路徑過長。請將整個資料夾移到較短的位置，例如 C:\\OCR2EPUB。\n"   \
    L"The folder path is too long. Move the whole folder somewhere shorter, " \
    L"such as C:\\OCR2EPUB."
#define MSG_MISSING                                                          \
    L"找不到或無法讀取程式檔案。請先將整個 ZIP 解壓縮，"                     \
    L"再從解壓縮後的資料夾執行 OCR2EPUB.exe。\n"                             \
    L"A program file is missing or unreadable. Extract the whole ZIP first, " \
    L"then run OCR2EPUB.exe from the extracted folder."
#define MSG_START                                                            \
    L"無法啟動 OCR2EPUB。\n"                                                 \
    L"OCR2EPUB could not be started."
#define MSG_WAIT                                                             \
    L"無法取得 OCR2EPUB 的執行結果。\n"                                      \
    L"The result of OCR2EPUB could not be read."
#define MSG_ABNORMAL                                                         \
    L"OCR2EPUB 未正常結束，結束代碼 %lu (0x%08lX)。\n"                       \
    L"OCR2EPUB ended abnormally with exit code %lu (0x%08lX)."

enum {
    EXIT_LAUNCHER = 125,
    DETAIL_CHARS = 512,
    TEXT_CHARS = 2048,
    COMMAND_CHARS = 3 * MAX_PATH
};

static BOOL self_test = FALSE;

/* Always terminates the output. Returns FALSE if it had to be truncated. */
static BOOL format(WCHAR *out, size_t count, const WCHAR *pattern, ...)
{
    va_list args;
    va_start(args, pattern);
    int length = _vsnwprintf(out, count, pattern, args);
    va_end(args);

    if (length >= 0 && (size_t)length < count)
        return TRUE;
    out[count - 1] = L'\0';
    return FALSE;
}

/* A dialog would block an unattended self-test, so that mode uses stderr. */
static void report(const WCHAR *text)
{
    if (!self_test) {
        MessageBoxW(NULL, text, APP_TITLE,
                    MB_OK | MB_ICONERROR | MB_SETFOREGROUND);
        return;
    }

    char utf8[TEXT_CHARS * 3];
    int size = WideCharToMultiByte(CP_UTF8, 0, text, -1, utf8,
                                   (int)sizeof utf8, NULL, NULL);
    HANDLE output = GetStdHandle(STD_ERROR_HANDLE);
    if (size > 0 && output != NULL && output != INVALID_HANDLE_VALUE) {
        DWORD written;
        utf8[size - 1] = '\n';
        WriteFile(output, utf8, (DWORD)size, &written, NULL);
    }
}

/* subject: the path or argument concerned. error: 0 if Windows gave none. */
static int fail(const WCHAR *reason, const WCHAR *subject, DWORD error)
{
    WCHAR text[TEXT_CHARS];

    if (error == ERROR_SUCCESS) {
        format(text, TEXT_CHARS, L"%ls\n\n%ls", reason, subject);
    } else {
        WCHAR detail[DETAIL_CHARS];
        if (FormatMessageW(FORMAT_MESSAGE_FROM_SYSTEM |
                               FORMAT_MESSAGE_IGNORE_INSERTS,
                           NULL, error, 0, detail, DETAIL_CHARS, NULL) == 0)
            detail[0] = L'\0';
        format(text, TEXT_CHARS, L"%ls\n\n%ls\n\nWindows error %lu: %ls",
               reason, subject, error, detail);
    }
    report(text);
    return EXIT_LAUNCHER;
}

/* wmain, not wWinMain: -municode calls it directly and it gets parsed args. */
int wmain(int argc, WCHAR **argv)
{
    const WCHAR *unsupported = NULL;
    for (int i = 1; i < argc; i++) {
        if (wcscmp(argv[i], SELF_TEST_ARG) == 0)
            self_test = TRUE;
        else
            unsupported = argv[i];
    }
    if (unsupported != NULL)
        return fail(MSG_ARGUMENT, unsupported, ERROR_SUCCESS);

    /* MAX_PATH is enough: CreateProcessW rejects a longer working directory. */
    WCHAR dir[MAX_PATH];
    DWORD length = GetModuleFileNameW(NULL, dir, MAX_PATH);
    if (length == 0)
        return fail(MSG_LOCATE, L"", GetLastError());
    if (length >= MAX_PATH)
        return fail(MSG_TOO_LONG, L"", ERROR_SUCCESS);
    WCHAR *separator = wcsrchr(dir, L'\\');
    if (separator == NULL)
        return fail(MSG_LOCATE, dir, ERROR_SUCCESS);
    *separator = L'\0';

    WCHAR python[MAX_PATH], app[MAX_PATH], entry[MAX_PATH];
    if (!format(python, MAX_PATH, L"%ls\\runtime\\pythonw.exe", dir) ||
        !format(app, MAX_PATH, L"%ls\\app", dir) ||
        !format(entry, MAX_PATH, L"%ls\\desktop_entry.py", app))
        return fail(MSG_TOO_LONG, dir, ERROR_SUCCESS);
    if (GetFileAttributesW(python) == INVALID_FILE_ATTRIBUTES)
        return fail(MSG_MISSING, python, GetLastError());
    if (GetFileAttributesW(entry) == INVALID_FILE_ATTRIBUTES)
        return fail(MSG_MISSING, entry, GetLastError());

    /* Windows paths cannot contain quotes, so plain quoting is sufficient. */
    WCHAR command[COMMAND_CHARS];
    format(command, COMMAND_CHARS, L"\"%ls\" -B \"%ls\"%ls", python, entry,
           self_test ? L" " SELF_TEST_ARG : L"");

    /* Settings of another Python installation would break the bundled one. */
    SetEnvironmentVariableW(L"PYTHONHOME", NULL);
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);

    STARTUPINFOW startup = { .cb = sizeof startup };
    if (self_test) {
        /* Inherited by the child: no blocking "missing DLL" or crash dialogs. */
        SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
        startup.dwFlags = STARTF_USESTDHANDLES;
        startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
        startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
        startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    }

    PROCESS_INFORMATION process;
    if (!CreateProcessW(python, command, NULL, NULL, self_test, 0, NULL, app,
                        &startup, &process))
        return fail(MSG_START, python, GetLastError());
    CloseHandle(process.hThread);

    DWORD code;
    if (WaitForSingleObject(process.hProcess, INFINITE) != WAIT_OBJECT_0 ||
        !GetExitCodeProcess(process.hProcess, &code))
        return fail(MSG_WAIT, python, GetLastError());
    CloseHandle(process.hProcess);

    /* pythonw has no console, so a crash would otherwise go unnoticed. Being
     * closed by a logoff or shutdown is not a crash and must not be delayed. */
    if (code != 0 && !self_test && !GetSystemMetrics(SM_SHUTTINGDOWN)) {
        WCHAR text[TEXT_CHARS];
        format(text, TEXT_CHARS, MSG_ABNORMAL, code, code, code, code);
        report(text);
    }
    return (int)code;
}
