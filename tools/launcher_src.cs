// Native Windows GUI launcher for CleanTool (no console flash, zero third-party deps).
// Launches the bundled official embeddable Python runtime inside _internal\.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("C盘清理助手")]
[assembly: AssemblyDescription("C 盘清理助手 — 简单、安全、可找回的 C 盘空间管理工具")]
[assembly: AssemblyProduct("C盘清理助手 (CleanTool)")]
[assembly: AssemblyCompany("CleanTool Open Source")]
[assembly: AssemblyVersion("1.6.0.4")]
[assembly: AssemblyFileVersion("1.6.0.4")]

internal static class CleanToolLauncher
{
    private static string QuoteArg(string arg)
    {
        if (string.IsNullOrEmpty(arg))
        {
            return "\"\"";
        }
        bool needsQuote = false;
        for (int i = 0; i < arg.Length; i++)
        {
            char c = arg[i];
            if (c == ' ' || c == '\t' || c == '"')
            {
                needsQuote = true;
                break;
            }
        }
        if (!needsQuote)
        {
            return arg;
        }
        var sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        for (int i = 0; i < arg.Length; i++)
        {
            char c = arg[i];
            if (c == '\\')
            {
                backslashes++;
            }
            else if (c == '"')
            {
                sb.Append('\\', backslashes * 2 + 1);
                sb.Append('"');
                backslashes = 0;
            }
            else
            {
                if (backslashes > 0)
                {
                    sb.Append('\\', backslashes);
                    backslashes = 0;
                }
                sb.Append(c);
            }
        }
        if (backslashes > 0)
        {
            sb.Append('\\', backslashes * 2);
        }
        sb.Append('"');
        return sb.ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string exePath = Assembly.GetExecutingAssembly().Location;
            string appDir = Path.GetDirectoryName(exePath) ?? AppDomain.CurrentDomain.BaseDirectory;
            string internalDir = Path.Combine(appDir, "_internal");
            string mainPy = Path.Combine(internalDir, "main.py");
            bool guiMode = (args == null || args.Length == 0);
            string pyExe = Path.Combine(internalDir, guiMode ? "pythonw.exe" : "python.exe");

            if (!File.Exists(pyExe) || !File.Exists(mainPy))
            {
                MessageBox.Show(
                    "未找到程序运行组件（_internal 目录不完整）。\n\n" +
                    "请先将压缩包完整解压到普通文件夹（不要在压缩包预览窗口中直接双击），然后再运行 CleanTool.exe。",
                    "C盘清理助手 — 启动提示",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning
                );
                return 2;
            }

            var argBuilder = new StringBuilder();
            argBuilder.Append(QuoteArg(mainPy));
            if (guiMode)
            {
                argBuilder.Append(" gui");
            }
            else
            {
                for (int i = 0; i < args.Length; i++)
                {
                    argBuilder.Append(' ');
                    argBuilder.Append(QuoteArg(args[i]));
                }
            }

            var psi = new ProcessStartInfo
            {
                FileName = pyExe,
                Arguments = argBuilder.ToString(),
                WorkingDirectory = appDir,
                UseShellExecute = false,
                CreateNoWindow = guiMode,
            };

            psi.EnvironmentVariables.Remove("PYTHONHOME");
            psi.EnvironmentVariables.Remove("PYTHONPATH");
            psi.EnvironmentVariables["CLEANTOOL_PACKAGED"] = "1";
            psi.EnvironmentVariables["CLEANTOOL_HOME"] = internalDir;
            psi.EnvironmentVariables["CLEANTOOL_INSTALL_DIR"] = appDir;
            psi.EnvironmentVariables["CLEANTOOL_APP_EXE"] = exePath;
            psi.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

            string tclDir = Path.Combine(internalDir, "tcl", "tcl8.6");
            string tkDir = Path.Combine(internalDir, "tcl", "tk8.6");
            if (Directory.Exists(tclDir))
            {
                psi.EnvironmentVariables["TCL_LIBRARY"] = tclDir;
            }
            if (Directory.Exists(tkDir))
            {
                psi.EnvironmentVariables["TK_LIBRARY"] = tkDir;
            }

            using (Process proc = Process.Start(psi))
            {
                if (proc == null)
                {
                    MessageBox.Show(
                        "无法启动程序进程，请检查杀毒软件是否拦截。",
                        "C盘清理助手 — 启动失败",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                    return 1;
                }
                if (!guiMode)
                {
                    proc.WaitForExit();
                    return proc.ExitCode;
                }
            }
            return 0;
        }
        catch (Exception ex)
        {
            MessageBox.Show(
                "启动 C盘清理助手 时发生异常：\n\n" + ex.Message,
                "C盘清理助手 — 启动失败",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return 1;
        }
    }
}
