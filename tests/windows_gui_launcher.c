/* Test-only launcher: isolated GUI process plus one transient actor DLL. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <tlhelp32.h>
#include <wchar.h>
#include <stdio.h>
#include <stdlib.h>

static int module_loaded(DWORD pid, const wchar_t *name)
{
  HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid);
  if(snapshot == INVALID_HANDLE_VALUE) return 0;
  MODULEENTRY32W entry; entry.dwSize = sizeof(entry);
  int found = 0;
  if(Module32FirstW(snapshot, &entry))
    do { if(!_wcsicmp(entry.szModule, name)) { found = 1; break; } }
    while(Module32NextW(snapshot, &entry));
  CloseHandle(snapshot); return found;
}
int wmain(int argc, wchar_t **argv)
{
  if(argc < 5) { fwprintf(stderr,L"usage: launcher.exe ACTOR.dll GUI.exe NEF [GUI-ARGS...]\n"); return 2; }
  wchar_t command[32768]; size_t used = 0; command[0] = L'\0';
  for(int i = 2; i < argc; i++)
  {
    if(wcschr(argv[i],L'"') || used + wcslen(argv[i]) + 4 >= 32768)
    { fwprintf(stderr,L"unsupported command argument\n"); return 2; }
    int written = _snwprintf(command + used,32768-used,L"%ls\"%ls\"", i == 2 ? L"" : L" ",argv[i]);
    if(written < 0) return 2;
    used += (size_t)written;
  }
  STARTUPINFOW startup = {0}; startup.cb = sizeof(startup);
  startup.dwFlags = STARTF_USESTDHANDLES;
  startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
  startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
  startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
  PROCESS_INFORMATION child = {0};
  if(!CreateProcessW(argv[2],command,NULL,NULL,TRUE,0,NULL,NULL,&startup,&child))
  { fwprintf(stderr,L"CreateProcessW failed: %lu\n",GetLastError()); return 3; }
  int ready = 0;
  for(int i = 0; i < 600; i++)
  {
    if(WaitForSingleObject(child.hProcess,0) == WAIT_OBJECT_0) break;
    if(module_loaded(child.dwProcessId,L"libcolorin.dll")) { ready = 1; break; }
    Sleep(100);
  }
  if(!ready) { fwprintf(stderr,L"colorin module not observed in GUI process\n"); TerminateProcess(child.hProcess,4); return 4; }
  const size_t bytes = (wcslen(argv[1])+1)*sizeof(wchar_t);
  void *remote = VirtualAllocEx(child.hProcess,NULL,bytes,MEM_COMMIT|MEM_RESERVE,PAGE_READWRITE);
  if(!remote || !WriteProcessMemory(child.hProcess,remote,argv[1],bytes,NULL))
  { fwprintf(stderr,L"actor allocation/write failed: %lu\n",GetLastError()); TerminateProcess(child.hProcess,5); return 5; }
  LPTHREAD_START_ROUTINE loader = (LPTHREAD_START_ROUTINE)GetProcAddress(GetModuleHandleW(L"kernel32.dll"),"LoadLibraryW");
  HANDLE thread = CreateRemoteThread(child.hProcess,NULL,0,loader,remote,0,NULL);
  if(!thread || WaitForSingleObject(thread,30000) != WAIT_OBJECT_0)
  { fwprintf(stderr,L"actor injection timed out: %lu\n",GetLastError()); TerminateProcess(child.hProcess,6); return 6; }
  DWORD loaded = 0; GetExitCodeThread(thread,&loaded); CloseHandle(thread); VirtualFreeEx(child.hProcess,remote,0,MEM_RELEASE);
  if(!loaded) { fwprintf(stderr,L"actor DLL failed to load\n"); TerminateProcess(child.hProcess,7); return 7; }
  if(WaitForSingleObject(child.hProcess,180000) != WAIT_OBJECT_0)
  { fwprintf(stderr,L"private GUI timed out\n"); TerminateProcess(child.hProcess,8); return 8; }
  DWORD code = 0; GetExitCodeProcess(child.hProcess,&code);
  CloseHandle(child.hThread); CloseHandle(child.hProcess);
  fwprintf(stderr,L"private GUI exited: %lu\n",code); return code ? 9 : 0;
}
