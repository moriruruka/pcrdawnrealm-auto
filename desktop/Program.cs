// The GUI lives in this process. Only the task worker and PCRCalculator run as children.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using System.Reflection;
[assembly: AssemblyTitle("黎明界自动工具")]
[assembly: AssemblyProduct("黎明界自动工具")]
[assembly: AssemblyVersion("2.0.0.0")]
[assembly: AssemblyFileVersion("2.0.0.0")]

internal static class Program
{
    [DllImport("kernel32", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern IntPtr LoadLibraryEx(string path, IntPtr file, uint flags);
    [DllImport("python312.dll", CallingConvention=CallingConvention.Cdecl)]
    private static extern int Py_Main(int argc, IntPtr argv);

    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string rt = Path.Combine(root, "runtime");
        string dll = Path.Combine(rt, "python312.dll");
        string log = Path.Combine(root, "state", "desktop-error.log");
        try {
            Directory.SetCurrentDirectory(root);
            Directory.CreateDirectory(Path.GetDirectoryName(log));
            if (!File.Exists(dll) || !File.Exists(Path.Combine(root, "app", "desktop.py")))
                throw new FileNotFoundException("请将 EXE 与 runtime、app、src 放在同一目录。");
            if (LoadLibraryEx(dll, IntPtr.Zero, 8) == IntPtr.Zero)
                throw new Win32Exception(Marshal.GetLastWin32Error());
            Environment.SetEnvironmentVariable("LNPCR_RUNTIME", Path.Combine(root, "state"));
            Environment.SetEnvironmentVariable("PYTHONPATH", null);
            Environment.SetEnvironmentVariable("PYTHONHOME", null);
            Environment.SetEnvironmentVariable("PYTHONUTF8", "1");
            var cmd = new List<string> {
                Path.Combine(rt, "python.exe"), "-I", "-B", "-X", "utf8", "-c",
                "import os,sys,runpy,traceback\n" +
                "sys.stderr=sys.stdout=open('state/desktop-error.log','a',encoding='utf-8',buffering=1)\n" +
                "sys.path.insert(0,os.path.abspath('app'))\n" +
                "try: runpy.run_module('desktop',run_name='__main__')\n" +
                "except Exception: traceback.print_exc();sys.exit(2)\n"
            };
            cmd.AddRange(args);
            IntPtr argv = Marshal.AllocHGlobal(IntPtr.Size * (cmd.Count+1));
            var mem = new List<IntPtr>();
            int rc;
            try {
                foreach (string a in cmd) mem.Add(Marshal.StringToHGlobalUni(a));
                mem.Add(IntPtr.Zero);
                Marshal.Copy(mem.ToArray(), 0, argv, mem.Count);
                rc = Py_Main(cmd.Count, argv);
            } finally {
                foreach (IntPtr p in mem) if (p != IntPtr.Zero) Marshal.FreeHGlobal(p);
                Marshal.FreeHGlobal(argv);
            }
            if (rc != 0 && args.Length == 0)
                MessageBox.Show("界面退出异常，详情见 " + log, "黎明界自动工具");
            return rc;
        } catch (Exception e) {
            try { File.AppendAllText(log, e.ToString()); } catch {}
            if (args.Length == 0) MessageBox.Show(e.Message, "黎明界自动工具");
            return 1;
        }
    }
}
