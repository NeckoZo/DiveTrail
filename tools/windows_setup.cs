using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using Microsoft.Win32;

internal static class WindowsSetup
{
    private const string AppName = "DiveTrail";
    private const string WindowTitle = "DiveTrail · 尾迹";
    private const string Marker = ".divetrail-install";

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBox(IntPtr window, string message, string title, uint type);

    [STAThread]
    private static int Main(string[] args)
    {
        string target = null;
        bool restartOnFailure = false;
        try
        {
            string programs = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                           "Programs");
            target = Path.Combine(programs, AppName);
            var assembly = Assembly.GetExecutingAssembly();
            var version = assembly.GetName().Version;
            bool automatic = args.Length > 0;
            Version from = null;
            if (automatic)
            {
                int parentPid;
                if (args.Length != 4 || args[0] != "--apply-update" || !Int32.TryParse(args[1], out parentPid) ||
                    parentPid <= 0 || !Version.TryParse(args[2], out from) || from.Build < 0 || from.Revision >= 0 ||
                    args[3] != version.ToString(3) || new Version(from.Major, from.Minor, from.Build, 0) >= version)
                    throw new InvalidOperationException("安装包版本与更新请求不符，请从发布页下载完整安装包。");
                WaitForApplication(parentPid, target);
                restartOnFailure = true;
            }
            else
            {
                if (MessageBox(IntPtr.Zero, "安装或升级 " + WindowTitle + " " + version.ToString(3) + "？\n\n" +
                               "程序目录：" + target + "\n记录保存在 Windows 的「文档」文件夹。", WindowTitle, 0x21) != 1)
                    return 0;
            }

            bool available;
            using (var marker = new Mutex(false, @"Local\AftermatchDesktop", out available))
            {
                if (!available)
                    throw new InvalidOperationException("请完全退出正在运行的尾迹或旧版程序，再重新安装。");
                using (Stream payload = assembly.GetManifestResourceStream("MatchLogPayload"))
                {
                    if (automatic)
                        InstallVerifiedUpdate(payload, target, version, from);
                    else
                        Install(payload, target, version);
                }
            }

            if (automatic)
            {
                Launch(target);
                return 0;
            }

            string message = "安装完成。可从开始菜单打开 DiveTrail。";
            try { CreateStartShortcut(target); }
            catch (Exception)
            {
                message = "安装完成。请打开以下文件启动尾迹：\n" + Path.Combine(target, AppName + ".exe");
            }
            try { UpdateStartup(programs, target); }
            catch (Exception)
            {
                message += "\n\n未能更新登录自启，请在尾迹的设置里重新打开。";
            }
            MessageBox(IntPtr.Zero, message, WindowTitle, 0x40);
            return 0;
        }
        catch (Exception error)
        {
            MessageBox(IntPtr.Zero, error.Message, WindowTitle, 0x10);
            if (restartOnFailure && target != null)
            {
                try { if (CheckInstallation(target) != null) Launch(target); }
                catch (Exception) { /* The manual installer remains available. */ }
            }
            return 1;
        }
    }

    private static void WaitForApplication(int pid, string target)
    {
        Process process;
        try { process = Process.GetProcessById(pid); }
        catch (ArgumentException) { return; }
        using (process)
        {
            if (process.HasExited)
                return;
            string expected = Path.Combine(target, "runtime", "pythonw.exe");
            if (!String.Equals(process.MainModule.FileName, expected, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("无法核对正在退出的尾迹进程。");
            if (!process.WaitForExit(30000))
                throw new InvalidOperationException("尾迹尚未完全退出，请稍后重新更新。");
        }
    }

    private static bool ApexRunning()
    {
        foreach (string name in new[] { "r5apex", "r5apex_dx12" })
        {
            Process[] processes = Process.GetProcessesByName(name);
            bool running = processes.Length != 0;
            foreach (Process process in processes)
                process.Dispose();
            if (running)
                return true;
        }
        return false;
    }

    private static void Launch(string target)
    {
        var start = new ProcessStartInfo(Path.Combine(target, AppName + ".exe"));
        start.WorkingDirectory = target;
        start.UseShellExecute = false;
        using (Process process = Process.Start(start)) { }
    }

    private static Version CheckInstallation(string folder)
    {
        if (!Directory.Exists(folder) && !File.Exists(folder))
            return null;
        string marker = Path.Combine(folder, Marker);
        Version version;
        if ((File.GetAttributes(folder) & FileAttributes.ReparsePoint) != 0 || !File.Exists(marker) ||
            (File.GetAttributes(marker) & FileAttributes.ReparsePoint) != 0 ||
            !Version.TryParse(File.ReadAllText(marker), out version))
            throw new InvalidOperationException("此位置已被其他文件使用，安装程序无法替换：\n" + folder);
        return version;
    }

    private static void InstallVerifiedUpdate(Stream payload, string target, Version version, Version from)
    {
        Version current = CheckInstallation(target);
        if (current == null || current.ToString(3) != from.ToString(3))
            throw new InvalidOperationException("本机安装版本已变化，请从尾迹重新发起更新。");
        if (ApexRunning())
            throw new InvalidOperationException("Apex 已启动，暂缓更新。退出游戏后可重新更新。");
        InstallPayload(payload, target, version, true);
    }

    private static void Install(Stream payload, string target, Version version)
    {
        InstallPayload(payload, target, version, false);
    }

    private static void InstallPayload(Stream payload, string target, Version version, bool automatic)
    {
        if (payload == null)
            throw new InvalidDataException("安装程序缺少文件，请重新下载。");
        target = Path.GetFullPath(target);
        string previous = target + ".previous";
        Version current = CheckInstallation(target);
        if (CheckInstallation(previous) != null)
        {
            if (current == null)
            {
                Directory.Move(previous, target);
                current = CheckInstallation(target);
            }
            else
                Retire(previous);
        }
        if (current != null && current > version)
            throw new InvalidOperationException("电脑上已经安装了更新版本的尾迹。");

        string staging = target + ".new-" + Guid.NewGuid().ToString("N");
        Directory.CreateDirectory(staging);
        try
        {
            Extract(payload, staging);
            if (!File.Exists(Path.Combine(staging, AppName + ".exe")) ||
                !File.Exists(Path.Combine(staging, "runtime", "pythonw.exe")))
                throw new InvalidDataException("安装包缺少必要文件，请重新下载。");
            File.WriteAllText(Path.Combine(staging, Marker), version.ToString());

            if (automatic && ApexRunning())
                throw new InvalidOperationException("Apex 已启动，暂缓更新。退出游戏后可重新更新。");
            if (current != null)
                Directory.Move(target, previous);
            try { Directory.Move(staging, target); }
            catch
            {
                if (current != null)
                    Directory.Move(previous, target);
                throw;
            }
            if (current != null)
            {
                try { Retire(previous); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
        finally { TryDelete(staging); }
    }

    private static void Extract(Stream payload, string staging)
    {
        string prefix = staging + Path.DirectorySeparatorChar;
        using (var archive = new ZipArchive(payload, ZipArchiveMode.Read))
        {
            foreach (var entry in archive.Entries)
            {
                string path = Path.GetFullPath(Path.Combine(staging, entry.FullName));
                if (!path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase) || entry.FullName.Contains(":"))
                    throw new InvalidDataException("安装包中的文件路径无效。");
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using (Stream source = entry.Open())
                using (Stream destination = new FileStream(path, FileMode.CreateNew))
                    source.CopyTo(destination);
            }
        }
    }

    private static void Retire(string folder)
    {
        // A failed cleanup must not leave a partially deleted rollback directory.
        string retired = folder + ".retired-" + Guid.NewGuid().ToString("N");
        Directory.Move(folder, retired);
        TryDelete(retired);
    }

    private static void TryDelete(string folder)
    {
        try { Directory.Delete(folder, true); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private static void CreateStartShortcut(string target)
    {
        string menu = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
        if (String.IsNullOrEmpty(menu))
            throw new DirectoryNotFoundException();
        string shortcutPath = Path.Combine(menu, AppName + ".lnk");
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic shortcut = shell.CreateShortcut(shortcutPath);
        shortcut.TargetPath = Path.Combine(target, AppName + ".exe");
        shortcut.WorkingDirectory = target;
        shortcut.IconLocation = Path.Combine(target, AppName + ".exe") + ",0";
        shortcut.Save();
    }

    private static void UpdateStartup(string programs, string target)
    {
        const string valueName = "Aftermatch";
        string oldCommand = "\"" + Path.Combine(programs, "Apex MatchLog", "Apex MatchLog.exe") + "\" --startup";
        string newExecutable = Path.Combine(target, AppName + ".exe");
        string newCommand = (newExecutable.Contains(" ") ? "\"" + newExecutable + "\"" : newExecutable) + " --startup";
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run", true))
        {
            string existing = key == null ? null : key.GetValue(valueName) as string;
            if (String.Equals(existing, oldCommand, StringComparison.OrdinalIgnoreCase))
                key.SetValue(valueName, newCommand, RegistryValueKind.String);
        }
    }
}
