/* Test-only launcher: starts a console program suspended, loads one DLL into it
   and lets it run. The DLL is loaded after the program's own import libraries
   and before its main thread, so what it changes holds from the first call.
   Returns the program's exit code. Its own failures print "windows_cli_launcher:",
   which the caller must look for, because some checks expect the program to fail. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

#define FAILED_TO_LAUNCH 120

static int fail(const wchar_t *what, HANDLE process)
{
  fwprintf(stderr, L"windows_cli_launcher: %ls failed: %lu\n", what, GetLastError());
  if(process) TerminateProcess(process, FAILED_TO_LAUNCH);
  return FAILED_TO_LAUNCH;
}

int wmain(int argc, wchar_t **argv)
{
  if(argc < 3) { fwprintf(stderr, L"windows_cli_launcher: usage: DLL PROGRAM [ARGS...]\n"); return FAILED_TO_LAUNCH; }

  static wchar_t command[32768];
  size_t used = 0;
  for(int i = 2; i < argc; i++)
  {
    const size_t length = wcslen(argv[i]);
    if(wcschr(argv[i], L'"') || (length && argv[i][length - 1] == L'\\') || used + length + 4 >= 32768)
    { fwprintf(stderr, L"windows_cli_launcher: unsupported argument\n"); return FAILED_TO_LAUNCH; }
    used += (size_t)swprintf(command + used, 32768 - used, L"%ls\"%ls\"", i == 2 ? L"" : L" ", argv[i]);
  }

  // The program ends with the launcher, so a caller's timeout leaves nothing behind.
  HANDLE job = CreateJobObjectW(NULL, NULL);
  JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = {0};
  limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
  if(!job || !SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits)))
    return fail(L"job object", NULL);

  STARTUPINFOW startup = {0};
  startup.cb = sizeof(startup);
  startup.dwFlags = STARTF_USESTDHANDLES;
  startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
  startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
  startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
  PROCESS_INFORMATION child = {0};
  if(!CreateProcessW(argv[2], command, NULL, NULL, TRUE, CREATE_SUSPENDED, NULL, NULL, &startup, &child))
    return fail(L"CreateProcessW", NULL);
  if(!AssignProcessToJobObject(job, child.hProcess)) return fail(L"job assignment", child.hProcess);

  const size_t bytes = (wcslen(argv[1]) + 1) * sizeof(wchar_t);
  void *remote = VirtualAllocEx(child.hProcess, NULL, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
  if(!remote || !WriteProcessMemory(child.hProcess, remote, argv[1], bytes, NULL))
    return fail(L"writing the DLL path", child.hProcess);
  LPTHREAD_START_ROUTINE load
      = (LPTHREAD_START_ROUTINE)(void *)GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "LoadLibraryW");
  HANDLE thread = CreateRemoteThread(child.hProcess, NULL, 0, load, remote, 0, NULL);
  if(!thread || WaitForSingleObject(thread, 60000) != WAIT_OBJECT_0) return fail(L"loading the DLL", child.hProcess);
  DWORD loaded = 0;
  if(!GetExitCodeThread(thread, &loaded) || !loaded) return fail(L"the DLL's start", child.hProcess);

  if(ResumeThread(child.hThread) == (DWORD)-1) return fail(L"ResumeThread", child.hProcess);
  if(WaitForSingleObject(child.hProcess, INFINITE) != WAIT_OBJECT_0) return fail(L"waiting", child.hProcess);
  DWORD code = FAILED_TO_LAUNCH;
  if(!GetExitCodeProcess(child.hProcess, &code)) return fail(L"GetExitCodeProcess", NULL);
  return (int)code;
}
