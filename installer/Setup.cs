using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Windows.Forms;

[assembly: AssemblyTitle("@NAME@ 公開版 セットアップ")]
[assembly: AssemblyProduct("@NAME@ 公開版")]
[assembly: AssemblyVersion("@NUMBER@")]
[assembly: AssemblyFileVersion("@NUMBER@")]
[assembly: AssemblyInformationalVersion("@VERSION@")]

internal static class Setup
{
    const string Title = "@NAME@ 公開版";
    const string Version = "@VERSION@";
    const string Caption = Title + " " + Version + " セットアップ";
    const string Prefix = "@STEM@/";
    static readonly string[] Labels = { Title, Title + " 管理画面" };
    static readonly string[] Targets = { "はじめに.html", "Start-App.cmd" };

    static void Check(bool ok, string message)
    {
        if (!ok) throw new InvalidDataException(message);
    }

    static void Plain(string path)
    {
        for (string p = path; p != null; p = Path.GetDirectoryName(p))
        {
            try
            {
                Check((File.GetAttributes(p) & FileAttributes.ReparsePoint) == 0,
                      "リンクや転送先のある場所は使えません。");
            }
            catch (FileNotFoundException) {}
            catch (DirectoryNotFoundException) {}
        }
    }

    static string Local(string variable, string suffix)
    {
        string root = Environment.GetEnvironmentVariable(variable);
        Check(root != null && root.Length >= 3 && root.Substring(1, 2) == @":\" &&
              Path.GetFullPath(root) == root && new DriveInfo(root).DriveType == DriveType.Fixed,
              "このPCの利用者用フォルダーが必要です。");
        string path = Path.Combine(root, suffix);
        Plain(path);
        return path;
    }

    static byte[] Hash(Stream stream)
    {
        using (var hash = SHA256.Create()) return hash.ComputeHash(stream);
    }

    static bool Same(string path, byte[] expected)
    {
        Plain(path);
        using (var file = File.OpenRead(path))
            return Convert.ToBase64String(Hash(file)) == Convert.ToBase64String(expected);
    }

    static string Destination(string root, ZipArchiveEntry entry)
    {
        Check(entry.FullName.StartsWith(Prefix, StringComparison.Ordinal), "ZIPの構成が違います。");
        string relative = entry.FullName.Substring(Prefix.Length).Replace('/', '\\');
        string file = Path.GetFullPath(Path.Combine(root, relative));
        Check(file.StartsWith(root + "\\", StringComparison.Ordinal) && !relative.Contains(":"),
              "ZIPの展開先が不正です。");
        Plain(file);
        return file;
    }

    static void Files(ZipArchive zip, string root, bool create)
    {
        foreach (var entry in zip.Entries)
        {
            string file = Destination(root, entry);
            if (create)
            {
                Directory.CreateDirectory(Path.GetDirectoryName(file));
                using (var input = entry.Open())
                using (var output = new FileStream(file, FileMode.CreateNew, FileAccess.Write))
                    input.CopyTo(output);
            }
            using (var input = entry.Open())
                Check(File.Exists(file) && Same(file, Hash(input)),
                      "展開先に別の内容があります。既存のファイルは置き換えません。");
        }
    }

    static void VerifyShortcut(dynamic shell, string path, string target, string home, string label)
    {
        Plain(path);
        dynamic link = shell.CreateShortcut(path);
        Check(File.Exists(path) && link.TargetPath == target && link.WorkingDirectory == home &&
              link.Arguments == "" && link.Description == label + " " + Version,
              "スタートメニューに別の同名の項目があります。");
    }

    static void Install(ZipArchive zip, string parent, string menu)
    {
        string home = Path.Combine(parent, Version);
        bool installed = Directory.Exists(parent);
        if (installed) Files(zip, home, false);
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        string[] links = new string[Labels.Length];
        for (int i = 0; i < links.Length; ++i)
        {
            links[i] = Path.Combine(menu, Labels[i] + ".lnk");
            Plain(links[i]);
            Check(!Directory.Exists(links[i]), "ショートカットと同名のフォルダーがあります。");
            if (File.Exists(links[i]))
            {
                Check(installed, "スタートメニューに同名の項目があります。");
                VerifyShortcut(shell, links[i], Path.Combine(home, Targets[i]), home, Labels[i]);
            }
        }

        string stage = parent + "-" + Guid.NewGuid().ToString("N");
        var created = new Dictionary<string, byte[]>();
        try
        {
            Plain(menu);
            Directory.CreateDirectory(menu);
            if (!installed)
            {
                Files(zip, Path.Combine(stage, Version), true);
                Plain(parent);
                Directory.Move(stage, parent);
            }
            for (int i = 0; i < links.Length; ++i)
            {
                Plain(links[i]);
                string target = Path.Combine(home, Targets[i]);
                Plain(target);
                if (!File.Exists(links[i]))
                {
                    string temp = Path.Combine(menu, Guid.NewGuid().ToString("N") + ".lnk");
                    try
                    {
                        dynamic link = shell.CreateShortcut(temp);
                        link.TargetPath = target;
                        link.WorkingDirectory = home;
                        link.Description = Labels[i] + " " + Version;
                        link.Save();
                        VerifyShortcut(shell, temp, target, home, Labels[i]);
                        byte[] hash;
                        using (var input = File.OpenRead(temp)) hash = Hash(input);
                        File.Move(temp, links[i]);
                        created.Add(links[i], hash);
                    }
                    finally { Plain(temp); File.Delete(temp); }
                }
                VerifyShortcut(shell, links[i], target, home, Labels[i]);
            }
        }
        catch
        {
            foreach (var pair in created)
                if (File.Exists(pair.Key) && Same(pair.Key, pair.Value)) File.Delete(pair.Key);
            // A published copy may already contain user files. Leave it for a retry.
            throw;
        }
        finally
        {
            // Never recursively delete a directory, even an unpublished staging area.
            if (Directory.Exists(stage))
            {
                foreach (var entry in zip.Entries)
                {
                    string file = Destination(Path.Combine(stage, Version), entry);
                    using (var input = entry.Open())
                        if (File.Exists(file) && Same(file, Hash(input))) File.Delete(file);
                    for (string p = Path.GetDirectoryName(file); p != stage; p = Path.GetDirectoryName(p))
                    {
                        if (!Directory.Exists(p) || Directory.GetFileSystemEntries(p).Length != 0) break;
                        Directory.Delete(p);
                    }
                }
                if (Directory.GetFileSystemEntries(stage).Length == 0) Directory.Delete(stage);
            }
        }
    }

    // Use a normal window for all three states, without system alert sounds.
    static bool Window(string heading, string details, bool confirm)
    {
        using (var form = new Form())
        using (var bodyFont = new Font("Yu Gothic UI", 10.5f))
        using (var emphasis = new Font(bodyFont, FontStyle.Bold))
        using (var titleFont = new Font(bodyFont.FontFamily, 17, FontStyle.Bold))
        {
            Color green = Color.FromArgb(9, 96, 82);
            form.Text = Caption;
            form.StartPosition = FormStartPosition.CenterScreen;
            form.FormBorderStyle = FormBorderStyle.FixedDialog;
            form.MinimizeBox = form.MaximizeBox = form.ShowIcon = false;
            form.Font = bodyFont;
            form.ForeColor = Color.FromArgb(24, 57, 51);
            form.BackColor = Color.FromArgb(246, 248, 244);
            int unit = bodyFont.Height;
            Rectangle area = Screen.FromControl(form).WorkingArea;
            int width = Math.Min(unit * 29, area.Width - 2 * unit);
            int textWidth = width - 2 * unit - SystemInformation.VerticalScrollBarWidth;
            int y = unit;
            var panel = new Panel { AutoScroll = true, Dock = DockStyle.Fill };
            Action<string, Font, Color> line = (text, font, color) =>
            {
                var label = new Label { Text = text, Font = font, ForeColor = color,
                    UseMnemonic = false, AutoSize = true, MaximumSize = new Size(textWidth, 0),
                    Location = new Point(unit, y) };
                panel.Controls.Add(label);
                y += label.PreferredHeight + unit / 3;
            };
            line(Title, titleFont, green);
            line("セットアップ   /   " + Version, bodyFont, green);
            y += unit / 2;
            line(heading, emphasis, form.ForeColor);
            line(details, bodyFont, form.ForeColor);
            if (confirm)
            {
                y += unit / 2;
                line("スタートメニューに追加するショートカット", emphasis, form.ForeColor);
                line(Labels[0] + "    ｜    案内とコツ帳（Python 不要）", bodyFont, form.ForeColor);
                line(Labels[1] + "    ｜    Python 3.13 が必要", bodyFont, form.ForeColor);
                y += unit / 2;
                line("Python の取得や接続設定の変更は行いません。", bodyFont, green);
            }
            var footer = new Panel { Height = 3 * unit, Dock = DockStyle.Bottom,
                BackColor = Color.FromArgb(222, 238, 230) };
            var cancel = new Button { Text = confirm ? "キャンセル" : "閉じる", DialogResult = DialogResult.Cancel,
                Size = new Size(unit * 6, unit * 2), Location = new Point(width - 7 * unit, unit / 2),
                FlatStyle = FlatStyle.Flat, BackColor = Color.White, TabIndex = 0 };
            footer.Controls.Add(cancel);
            if (confirm)
            {
                var install = new Button { Text = "インストール", DialogResult = DialogResult.OK,
                    Size = new Size(unit * 7, unit * 2), Location = new Point(width - 15 * unit, unit / 2),
                    FlatStyle = FlatStyle.Flat, BackColor = green, ForeColor = Color.White, TabIndex = 1 };
                footer.Controls.Add(install);
            }
            form.Controls.Add(panel);
            form.Controls.Add(footer);
            form.ClientSize = new Size(width, Math.Min(y + 4 * unit, area.Height - 3 * unit));
            form.CancelButton = form.AcceptButton = cancel;
            form.Shown += delegate { cancel.Focus(); };
            return form.ShowDialog() == DialogResult.OK;
        }
    }

    [STAThread]
    static int Main()
    {
        Application.EnableVisualStyles();
        try
        {
            string parent = Local("LOCALAPPDATA", @"Programs\@STEM@-Public");
            string menu = Local("APPDATA", @"Microsoft\Windows\Start Menu\Programs");
            if (!Window("この利用者だけに全体版をインストールします",
                        @"インストール先　%LOCALAPPDATA%\Programs\@STEM@-Public\" + Version,
                        true)) return 2;
            using (Stream data = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload"))
            {
                Check(BitConverter.ToString(Hash(data)).Replace("-", "").ToLowerInvariant() == "@HASH@",
                      "内蔵ZIPの照合に失敗しました。配布元のファイルを確認してください。");
                data.Position = 0;
                using (var zip = new ZipArchive(data, ZipArchiveMode.Read))
                    Install(zip, parent, menu);
            }
            Window("準備ができました", "スタートメニューの「" + Title + "」を開いてください。", false);
            return 0;
        }
        catch (Exception e)
        {
            Window("セットアップを完了できませんでした", e.Message +
                   "\n\n展開済みの本体は残ります。既存の項目とアクセス権を確認し、再実行してください。", false);
            return 1;
        }
    }
}
