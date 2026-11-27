using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
using UnityEngine;

/// <summary>
/// Accepts files dragged from Explorer onto the player window (Windows standalone only).
/// Unity has no drop API for players, so this watches the window's WM_DROPFILES messages
/// through a thread message hook.
/// </summary>
internal static class WindowFileDrop
{
    private const int WhGetMessage = 3;
    private const uint WmDropFiles = 0x0233;
    private delegate IntPtr HookProc(int code, IntPtr wParam, IntPtr lParam);
    private delegate bool EnumWindowsProc(IntPtr window, IntPtr parameter);

    private static readonly ConcurrentQueue<string> dropped = new();
    private static HookProc callback;
    private static IntPtr hook, window;

    public static bool Installed => hook != IntPtr.Zero;

    public static void Install()
    {
        if (hook != IntPtr.Zero || Application.isEditor || Application.platform != RuntimePlatform.WindowsPlayer) return;
        uint thread = GetCurrentThreadId();
        window = IntPtr.Zero;
        EnumThreadWindows(thread, FindUnityWindow, IntPtr.Zero);
        if (window == IntPtr.Zero) return;
        callback = OnMessage;
        hook = SetWindowsHookEx(WhGetMessage, callback, IntPtr.Zero, thread);
        if (hook != IntPtr.Zero) DragAcceptFiles(window, true);
    }

    public static void Uninstall()
    {
        if (hook == IntPtr.Zero) return;
        UnhookWindowsHookEx(hook);
        hook = IntPtr.Zero;
        if (window != IntPtr.Zero) DragAcceptFiles(window, false);
    }

    /// <summary>Paths dropped since the last call, oldest first.</summary>
    public static IEnumerable<string> TakeDropped()
    {
        while (dropped.TryDequeue(out var path)) yield return path;
    }

    [AOT.MonoPInvokeCallback(typeof(EnumWindowsProc))]
    private static bool FindUnityWindow(IntPtr candidate, IntPtr parameter)
    {
        var name = new StringBuilder(64);
        GetClassName(candidate, name, name.Capacity);
        if (name.ToString() != "UnityWndClass") return true;
        window = candidate;
        return false;
    }

    [AOT.MonoPInvokeCallback(typeof(HookProc))]
    private static IntPtr OnMessage(int code, IntPtr wParam, IntPtr lParam)
    {
        if (code == 0)
        {
            var message = Marshal.PtrToStructure<Message>(lParam);
            if (message.Id == WmDropFiles)
            {
                uint count = DragQueryFile(message.WParam, 0xFFFFFFFF, null, 0);
                for (uint i = 0; i < count; i++)
                {
                    uint length = DragQueryFile(message.WParam, i, null, 0);
                    var path = new StringBuilder((int)length + 1);
                    DragQueryFile(message.WParam, i, path, length + 1);
                    dropped.Enqueue(path.ToString());
                }
                DragFinish(message.WParam);
            }
        }
        return CallNextHookEx(hook, code, wParam, lParam);
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Message
    {
        public IntPtr Window;
        public uint Id;
        public IntPtr WParam;
        public IntPtr LParam;
        public uint Time;
        public int X, Y;
    }

    [DllImport("user32.dll")] private static extern IntPtr SetWindowsHookEx(int id, HookProc callback, IntPtr module, uint thread);
    [DllImport("user32.dll")] private static extern bool UnhookWindowsHookEx(IntPtr hook);
    [DllImport("user32.dll")] private static extern IntPtr CallNextHookEx(IntPtr hook, int code, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] private static extern bool EnumThreadWindows(uint thread, EnumWindowsProc callback, IntPtr parameter);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr window, StringBuilder name, int capacity);
    [DllImport("kernel32.dll")] private static extern uint GetCurrentThreadId();
    [DllImport("shell32.dll")] private static extern void DragAcceptFiles(IntPtr window, bool accept);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)] private static extern uint DragQueryFile(IntPtr drop, uint index, StringBuilder file, uint capacity);
    [DllImport("shell32.dll")] private static extern void DragFinish(IntPtr drop);
}
