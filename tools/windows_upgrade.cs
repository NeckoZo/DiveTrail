using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;

internal static class WindowsUpgrade
{
#if DIVETRAIL_PORTABLE
    private const string AppName = "DiveTrail · 尾迹";
    private const string LauncherName = "DiveTrail.exe";
#else
    private const string AppName = "Apex MatchLog";
    private const string LauncherName = "Apex MatchLog.exe";
#endif

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBox(IntPtr window, string message, string title, uint type);

    [STAThread]
    private static int Main()
    {
        string work = null;
        try
        {
            string target = AppDomain.CurrentDomain.BaseDirectory;
            string runtime = Path.Combine(target, "runtime", "python.exe");
            string launcher = Path.Combine(target, LauncherName);
#if DIVETRAIL_PORTABLE
            if (File.Exists(Path.Combine(target, ".apex-matchlog-install")) ||
                File.Exists(Path.Combine(target, ".divetrail-install")))
                throw new InvalidOperationException("这里是安装版目录，请运行完整版 DiveTrail 安装包升级。");
            if (!File.Exists(runtime) || !File.Exists(Path.Combine(target, "portable-entry.py")) ||
                (!File.Exists(launcher) && !File.Exists(Path.Combine(target, "Apex MatchLog.exe"))))
                throw new InvalidOperationException("请把升级程序放进原便携版目录，与 Apex MatchLog.exe 或 DiveTrail.exe 放在一起后再运行。");
#else
            if (!File.Exists(runtime) || !File.Exists(launcher) ||
                (!File.Exists(Path.Combine(target, "portable-entry.py")) &&
                 !File.Exists(Path.Combine(target, ".apex-matchlog-install"))))
                throw new InvalidOperationException("请把升级程序放在 Apex MatchLog.exe 所在的文件夹里，再双击运行。");
#endif
            string version = Assembly.GetExecutingAssembly().GetName().Version.ToString(3);
            if (MessageBox(IntPtr.Zero, "升级到 " + AppName + " " + version + "？\n\n" +
                           "请先在系统托盘选择「完全退出」。战绩、截图和设置会留在原目录。\n\n" +
                           "升级目录\n" + target, AppName, 0x21) != 1)
                return 0;

            string scratch = Path.Combine(Path.GetTempPath(), "divetrail-upgrade-" + Guid.NewGuid().ToString("N"));
            if (Directory.Exists(scratch) || File.Exists(scratch))
                throw new IOException("无法创建升级工作目录，请重试。");
            Directory.CreateDirectory(scratch);
            work = scratch;
            string archivePath = Path.Combine(work, "update.zip");
            using (Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("MatchLogUpdate"))
            using (Stream archiveFile = File.Create(archivePath))
                payload.CopyTo(archiveFile);
            string script = Path.Combine(work, "apply_update.py");
            using (Stream archiveFile = File.OpenRead(archivePath))
            using (var archive = new ZipArchive(archiveFile, ZipArchiveMode.Read))
            using (Stream source = archive.GetEntry("apply_update.py").Open())
            using (Stream destination = File.Create(script))
                source.CopyTo(destination);

            // GetFullPath removes trailing separators from the target argument except for a drive root.
            string arguments = "-B -X utf8 \"" + script + "\" \"" + archivePath + "\" \"" +
                               Path.GetFullPath(target).TrimEnd(Path.DirectorySeparatorChar) + "\\.\"";
            var start = new ProcessStartInfo(runtime, arguments);
            start.WorkingDirectory = target;
            start.UseShellExecute = false;
            start.RedirectStandardOutput = true;
            start.StandardOutputEncoding = System.Text.Encoding.UTF8;
            start.CreateNoWindow = true;
            using (Process process = Process.Start(start))
            {
                string result = process.StandardOutput.ReadToEnd().Trim();
                process.WaitForExit();
                if (process.ExitCode != 0)
                    throw new InvalidOperationException(result.Length > 0 ? result : "无法完成升级。请保留软件目录后重试。");
                if (MessageBox(IntPtr.Zero, result + "\n\n现在打开 " + AppName + "？", AppName, 0x24) == 6)
                    Process.Start(new ProcessStartInfo(launcher) { WorkingDirectory = target });
            }
            return 0;
        }
        catch (Exception error)
        {
            MessageBox(IntPtr.Zero, error.Message, AppName, 0x10);
            return 1;
        }
        finally
        {
            if (work != null)
            {
                try
                {
                    if ((File.GetAttributes(work) & FileAttributes.ReparsePoint) == 0)
                    {
                        File.Delete(Path.Combine(work, "update.zip"));
                        File.Delete(Path.Combine(work, "apply_update.py"));
                        Directory.Delete(work);
                    }
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
    }
}
