using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using UnityEngine;

internal sealed class PathPicker
{
    private Task<string> pending;
    private string field, resultField, result;
    private bool folderMode;
    public bool IsOpen => pending != null;

    public void Open(string field, string title, string pattern, string current, bool save = false)
    {
        if (IsOpen) return;
        this.field = field;
        folderMode = pattern == null;
        current = current.Trim().Trim('"');
        string initialFolder = InitialFolder(current, field);
        string filename = save ? Path.GetFileName(current) : null;
        IntPtr owner = GetActiveWindow();
        if (owner == IntPtr.Zero)
        {
            using var process = Process.GetCurrentProcess();
            owner = process.MainWindowHandle;
        }
        var completion = new TaskCompletionSource<string>();
        var thread = new Thread(() =>
        {
            try { completion.SetResult(ShowDialog(owner, title, pattern, initialFolder, filename, save)); }
            catch (Exception ex) { completion.SetException(ex); }
        }) { IsBackground = true, Name = "Windows file dialog" };
        thread.SetApartmentState(ApartmentState.STA);
        pending = completion.Task;
        thread.Start();
    }

    public void Poll(Action<string> onError)
    {
        if (pending == null || !pending.IsCompleted) return;
        var completed = pending;
        pending = null;
        try
        {
            var selected = completed.GetAwaiter().GetResult();
            if (selected == null) return;
            resultField = field;
            result = selected;
            PlayerPrefs.SetString("file-dialog:" + field, folderMode ? selected : Path.GetDirectoryName(selected));
            PlayerPrefs.Save();
            UnityEngine.Debug.Log($"Windows dialog returned a path for {field}.");
        }
        catch (Exception ex)
        {
            onError("Windows 선택창을 열 수 없습니다. " + ex.Message);
            UnityEngine.Debug.LogException(ex);
        }
    }

    public string Take(string key)
    {
        if (key != resultField) return null;
        resultField = null;
        return result;
    }

    private static string InitialFolder(string path, string field)
    {
        try
        {
            if (Directory.Exists(path)) return Path.GetFullPath(path);
            if (Path.IsPathRooted(path))
            {
                string parent = Path.GetDirectoryName(path);
                if (Directory.Exists(parent)) return parent;
            }
        }
        catch (ArgumentException) { }
        string recent = PlayerPrefs.GetString("file-dialog:" + field);
        if (Directory.Exists(recent)) return recent;
        string downloads = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads");
        return Directory.Exists(downloads) ? downloads : null;
    }

    private static string ShowDialog(IntPtr owner, string title, string pattern, string folder, string filename, bool save)
    {
        int initialized = OleInitialize(IntPtr.Zero);
        Marshal.ThrowExceptionForHR(initialized);
        try { return ShowInitializedDialog(owner, title, pattern, folder, filename, save); }
        finally { OleUninitialize(); }
    }

    private static string ShowInitializedDialog(IntPtr owner, string title, string pattern, string folder, string filename, bool save)
    {
        var clsid = new Guid(save ? "C0B4E2F3-BA21-4773-8DBA-335EC946EB8B" : "DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7");
        var dialog = (IFileDialog)Activator.CreateInstance(Type.GetTypeFromCLSID(clsid, true));
        try
        {
            const uint noChangeDirectory = 0x8, fileSystem = 0x40, existingPath = 0x800, existingFile = 0x1000;
            const uint pickFolders = 0x20, overwritePrompt = 0x2;
            dialog.GetOptions(out uint options);
            options |= noChangeDirectory | fileSystem | existingPath;
            if (pattern == null)
            {
                options = (options | pickFolders) & ~existingFile;
                dialog.SetOkButtonLabel("폴더 선택");
            }
            else
            {
                dialog.SetFileTypes(1, new[] { new FileFilter { Name = title, Pattern = pattern } });
                if (save)
                {
                    options |= overwritePrompt;
                    dialog.SetDefaultExtension(pattern.TrimStart('*', '.'));
                    if (!string.IsNullOrEmpty(filename)) dialog.SetFileName(filename);
                }
                else options |= existingFile;
            }
            dialog.SetOptions(options);
            dialog.SetTitle(title);
            var itemId = typeof(IShellItem).GUID;
            if (folder != null && SHCreateItemFromParsingName(folder, IntPtr.Zero, ref itemId, out var initial) >= 0)
            {
                try { dialog.SetFolder(initial); }
                finally { Marshal.ReleaseComObject(initial); }
            }
            int hr = dialog.Show(owner);
            if (hr == unchecked((int)0x800704C7)) return null;
            Marshal.ThrowExceptionForHR(hr);
            dialog.GetResult(out var selected);
            try
            {
                selected.GetDisplayName(0x80058000, out var name);
                try { return Marshal.PtrToStringUni(name); }
                finally { Marshal.FreeCoTaskMem(name); }
            }
            finally { Marshal.ReleaseComObject(selected); }
        }
        finally { Marshal.ReleaseComObject(dialog); }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct FileFilter
    {
        [MarshalAs(UnmanagedType.LPWStr)] public string Name;
        [MarshalAs(UnmanagedType.LPWStr)] public string Pattern;
    }

    [ComImport, Guid("42F85136-DB7E-439C-85F1-E4075D135FC8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr parent);
        void SetFileTypes(uint count, [MarshalAs(UnmanagedType.LPArray, SizeParamIndex = 0)] FileFilter[] filters);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IntPtr events, out uint cookie);
        void Unadvise(uint cookie);
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder(IShellItem folder);
        void SetFolder(IShellItem folder);
        void GetFolder(out IShellItem folder);
        void GetCurrentSelection(out IShellItem item);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName(out IntPtr name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetResult(out IShellItem item);
        void AddPlace(IShellItem item, int alignment);
        void SetDefaultExtension([MarshalAs(UnmanagedType.LPWStr)] string extension);
    }

    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem
    {
        void BindToHandler(IntPtr context, ref Guid handler, ref Guid iid, out IntPtr result);
        void GetParent(out IShellItem parent);
        void GetDisplayName(uint type, out IntPtr name);
    }

    [DllImport("shell32.dll", ExactSpelling = true, CharSet = CharSet.Unicode)]
    private static extern int SHCreateItemFromParsingName(string path, IntPtr binding, ref Guid iid, out IShellItem item);
    [DllImport("ole32.dll")] private static extern int OleInitialize(IntPtr reserved);
    [DllImport("ole32.dll")] private static extern void OleUninitialize();
    [DllImport("user32.dll")] private static extern IntPtr GetActiveWindow();
}
