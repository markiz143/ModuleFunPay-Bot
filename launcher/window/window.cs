// Окно запуска и установщик. Собирается компилятором из Windows, поэтому только C# 5.
// start.py и first_run.py пишут экраны по одному JSON в строке, окно отвечает строкой текста.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Shapes;
using System.Windows.Threading;
using Microsoft.Win32;
using Path = System.IO.Path;

[assembly: AssemblyTitle("ModuleFunPay")]
[assembly: AssemblyProduct("ModuleFunPay")]

static class Program
{
    const int StopSeconds = 60, Blocks = 20, FrameHeight = 388, LoopMilliseconds = 3000;
    const string Name = "ModuleFunPay", RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    const string RemoveKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\ModuleFunPay";
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string Home = Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA") ?? "", Name) + "\\";
    static readonly string Me = Path.Combine(Root, "Запуск.exe");
    static readonly Brush Green = Color("#2FE0A5"), Dark = Color("#0A2E6E");
    static Window window;
    static Process bot;
    static StreamWriter answers;
    static Mutex one;
    static string link, code, shown;
    static readonly Stopwatch clock = new Stopwatch();
    static WriteableBitmap picture;
    static byte[] rows;
    static int tick, count, step = -1;

    static T Get<T>(string name) where T : class { return (T)window.FindName(name); }

    [STAThread]
    static void Main(string[] options)
    {
        bool installer = Resource("payload.zip") != null, remove = Array.IndexOf(options, "--remove") >= 0;
        if (remove && !Sure()) return;
        if (installer && File.Exists(Home + @"program\installed"))
        {
            OpenInstalled();
            return;
        }
        string id;
        using (var sha = SHA256.Create())
            id = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(Root.ToLowerInvariant())), 0, 8);
        bool mine;
        one = new Mutex(true, "ModuleFunPay-" + id, out mine);
        var show = new EventWaitHandle(false, EventResetMode.AutoReset, "ModuleFunPay-show-" + id);
        if (!mine)
        {
            if (remove)
            {
                MessageBox.Show("Сначала закрой окно бота, потом удали его ещё раз.", Name);
                return;
            }
            show.Set();
            return;
        }
        if (remove)
        {
            Remove();
            return;
        }

        var app = new Application();
        window = (Window)XamlReader.Load(Resource("window.xaml"));
        var logo = BitmapFrame.Create(Resource("logo.png"), BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
        Get<Image>("SmallLogo").Source = logo;
        foreach (var name in new[] { "SmallLogo", "Picture" }) RenderOptions.SetBitmapScalingMode(Get<Image>(name), BitmapScalingMode.HighQuality);
        for (int i = 0; i < Blocks; i++) Get<Panel>("Blocks").Children.Add(new Rectangle { Margin = new Thickness(2, 0, 2, 0) });
        window.Icon = BitmapFrame.Create(Resource("icon.ico"), BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
        Get<Border>("Frame").MouseLeftButtonDown += delegate(object sender, MouseButtonEventArgs e) { if (e.ButtonState == MouseButtonState.Pressed) window.DragMove(); };
        window.Activated += delegate { Move(); };
        window.StateChanged += delegate { Move(); };

        Click("Close", delegate { window.Close(); });
        Click("Minimize", delegate { window.WindowState = WindowState.Minimized; });
        Click("OpenFather", delegate { Open("https://t.me/BotFather"); });
        Click("CopyCommand", delegate { Copy("/newbot", "CopyCommand"); });
        Click("CopyCode", delegate { Copy(code, "CopyCode"); });
        Click("PasteToken", delegate { Paste(Get<TextBox>("Token")); });
        Click("SendToken", delegate { Answer("Token", "SendToken"); });
        Click("SendProxy", delegate { Answer("Proxy", "SendProxy"); });
        Click("PlainButton", delegate
        {
            if (shown == "error") window.Close();
            else Open(link);
        });
        Click<CheckBox>("AutoStart", delegate { AutoStart(Get<CheckBox>("AutoStart").IsChecked == true); });
        Get<TextBox>("Token").KeyDown += delegate(object sender, KeyEventArgs e) { if (e.Key == Key.Enter) Answer("Token", "SendToken"); };
        Get<TextBox>("Proxy").KeyDown += delegate(object sender, KeyEventArgs e) { if (e.Key == Key.Enter) Answer("Proxy", "SendProxy"); };

        ThreadPool.RegisterWaitForSingleObject(show, delegate { window.Dispatcher.BeginInvoke(new Action(ToFront)); }, null, -1, false);
        window.Closed += delegate { one.ReleaseMutex(); };
        app.SessionEnding += delegate { Stop(4); };
        app.DispatcherUnhandledException += delegate(object sender, DispatcherUnhandledExceptionEventArgs e) { Stop(StopSeconds); };

        if (installer)
        {
            step = 0;
            Plain("install", "Устанавливаю бота", "Это займёт до минуты");
            new Thread(Install) { IsBackground = true }.Start();
        }
        else
        {
            if (Array.IndexOf(options, "--minimized") >= 0) window.WindowState = WindowState.Minimized;
            if (!File.Exists(Path.Combine(Root, @"data\settings.json"))) step = 0;
            Plain("wait", "Запускаю бота", "Это займёт до минуты");
            Start();
        }
        app.Run(window);
        Stop(StopSeconds);
    }

    static Stream Resource(string name) { return Assembly.GetExecutingAssembly().GetManifestResourceStream(name); }

    static void Click(string name, RoutedEventHandler action) { Click<Button>(name, action); }

    static void Click<T>(string name, RoutedEventHandler action) where T : ButtonBase { Get<T>(name).Click += action; }

    static void ToFront()
    {
        if (window.WindowState == WindowState.Minimized) window.WindowState = WindowState.Normal;
        window.Activate();
    }

    static void Start()
    {
        string python = Path.Combine(Root, @"program\python\python.exe"), script = Path.Combine(Root, @"program\start.py");
        if (!File.Exists(python) || !File.Exists(script))
        {
            Plain("error", "Распакуй архив", "Распакуй архив целиком в любую папку и открой «Запуск» там");
            return;
        }
        var info = new ProcessStartInfo(python, "-s -X utf8 \"" + script + "\"")
        {
            WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true,
            RedirectStandardOutput = true, StandardOutputEncoding = new UTF8Encoding(false)
        };
        try
        {
            bot = Process.Start(info);
        }
        catch (Exception)
        {
            Plain("error", "Не запустилось", "Windows не дала запустить бота. Проверь, не заблокировал ли его антивирус");
            return;
        }
        answers = new StreamWriter(bot.StandardInput.BaseStream, new UTF8Encoding(false)) { AutoFlush = true };
        bot.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e)
        {
            string line = e.Data;
            window.Dispatcher.BeginInvoke(new Action(delegate { if (line == null) Ended(); else Show(line); }));
        };
        bot.BeginOutputReadLine();
    }

    static void Ended()
    {
        if (shown != "error") Plain("error", "Бот не запустился", "Подробности в папке data\\logs");
    }

    static void Stop(int seconds)
    {
        if (bot == null) return;
        try { answers.Close(); } catch (IOException) { }
        try { if (!bot.WaitForExit(seconds * 1000)) bot.Kill(); } catch (InvalidOperationException) { }
        bot = null;
    }

    static void Show(string line)
    {
        Dictionary<string, object> message;
        try { message = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(line); }
        catch (Exception) { return; }
        if (message == null) return;
        string screen = Text(message, "screen"), text = Text(message, "text");
        if (screen == "token" || screen == "owner") step = 1;
        else if (screen == "wait" && step >= 1) step = 2;
        else if (screen == "work" && step >= 0) step = 3;
        if (screen == "token") Ask(screen, "TokenScreen", "Token", "SendToken", "TokenError", text);
        else if (screen == "proxy") Ask(screen, "ProxyScreen", "Proxy", "SendProxy", "ProxyError", text);
        else if (screen == "wait") Plain(screen, "Запускаю бота", text);
        else if (screen == "error") Plain(screen, "Бот не запустился", text);
        else if (screen == "owner" || screen == "work")
        {
            link = Text(message, "link");
            Get<TextBlock>("BotName").Text = "@" + Text(message, "name");
            code = Text(message, "code");
            Get<ItemsControl>("Digits").ItemsSource = code.Select(digit => digit.ToString()).ToList();
            if (screen == "owner") Plain(screen, "Остался один шаг", "Открой своего бота и нажми «Старт»");
            else
            {
                FirstAutoStart();
                Plain(screen, "Бот работает", "Не закрывай это окно, иначе бот остановится. Свернуть можно");
            }
        }
    }

    static string Text(Dictionary<string, object> message, string name)
    {
        object value;
        return message.TryGetValue(name, out value) ? value as string ?? "" : "";
    }

    static void Visible(string name, bool visible)
    {
        Get<FrameworkElement>(name).Visibility = visible ? Visibility.Visible : Visibility.Collapsed;
    }

    static void Switch(string screen, string panel)
    {
        bool other = shown != screen;
        shown = screen;
        foreach (var name in new[] { "TokenScreen", "ProxyScreen", "PlainScreen" }) Visible(name, name == panel);
        Visible("Chat", panel == "TokenScreen");
        Visible("Glow", panel != "TokenScreen");
        Visible("Picture", panel != "TokenScreen");
        Visible("Track", step >= 0 && screen != "proxy" && screen != "error");
        for (int i = 0; i < 3; i++)
        {
            var mark = Get<Rectangle>("Step" + i);
            mark.Fill = i < step ? Green : i == step ? Brushes.White : null;
            mark.Stroke = i > step ? Color("#8CC4F5") : null;
        }
        if (!other) return;
        Load(panel == "TokenScreen" ? null : screen == "proxy" ? "error" : screen);
        Fit();
        Move();
    }

    static void Fit()
    {
        var area = SystemParameters.WorkArea;
        var all = Get<FrameworkElement>("All");
        double width = Get<Border>("Frame").Width + 60, height = Get<Border>("Frame").Height + 60;
        double scale = Math.Min(1, Math.Min(area.Width / width, area.Height / height));
        var old = all.LayoutTransform as ScaleTransform;
        if (old != null && old.ScaleX == scale) return;
        all.LayoutTransform = new ScaleTransform(scale, scale);
        foreach (var name in new[] { "Shadow", "Sky" }) Get<Border>(name).CacheMode = new BitmapCache(scale * Dpi());
        window.Left = area.Left + (area.Width - width * scale) / 2;
        window.Top = area.Top + (area.Height - height * scale) / 2;
    }

    static double Dpi()
    {
        using (var key = Registry.CurrentUser.OpenSubKey(@"Control Panel\Desktop\WindowMetrics"))
            return Math.Max(1, (key == null ? null : key.GetValue("AppliedDPI") as int?).GetValueOrDefault(96) / 96.0);
    }

    // В картинке кадры сложены строками: первая строка всех кадров, потом вторая строка всех кадров.
    static void Load(string name)
    {
        picture = null;
        rows = null;
        if (name == null) return;
        var sheet = new PngBitmapDecoder(Resource(name + ".png"), BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad).Frames[0];
        count = sheet.PixelHeight / FrameHeight;
        rows = new byte[sheet.PixelWidth * sheet.PixelHeight];
        sheet.CopyPixels(rows, sheet.PixelWidth, 0);
        picture = new WriteableBitmap(sheet.PixelWidth, FrameHeight, 96, 96, PixelFormats.Indexed8, sheet.Palette);
        Get<Image>("Picture").Source = picture;
        Draw(0);
        GC.Collect();
    }

    static void Draw(int frame)
    {
        int width = picture.PixelWidth;
        picture.WritePixels(new Int32Rect(0, 0, width, FrameHeight), rows, width * count, frame * width);
    }

    static bool Busy() { return shown == "install" || shown == "wait"; }

    static void Move()
    {
        tick = 0;
        CompositionTarget.Rendering -= Tick;
        if (picture == null || window.WindowState == WindowState.Minimized) return;
        clock.Restart();
        CompositionTarget.Rendering += Tick;
    }

    static void Tick(object sender, EventArgs e)
    {
        int next = (int)(clock.ElapsedMilliseconds * count / LoopMilliseconds);
        if (next == tick) return;
        bool last = !Busy() && next >= 2 * count;
        tick = last ? 0 : next;
        Draw(tick % count);
        if (shown == "wait") Light(block => (block - clock.ElapsedMilliseconds / 200 % Blocks + Blocks) % Blocks < 5);
        if (last) CompositionTarget.Rendering -= Tick;
    }

    static void Light(Func<int, bool> on)
    {
        var blocks = Get<Panel>("Blocks").Children;
        for (int i = 0; i < Blocks; i++) ((Rectangle)blocks[i]).Fill = on(i) ? Green : Dark;
    }

    static void Part(int part)
    {
        Get<TextBlock>("Percent").Text = part + "%";
        Light(block => block < part * Blocks / 100);
    }

    static Brush Color(string color) { return (Brush)new BrushConverter().ConvertFromString(color); }

    static void Ask(string screen, string panel, string field, string button, string error, string text)
    {
        Switch(screen, panel);
        Get<TextBlock>(error).Text = text;
        Visible(error, text != "");
        Get<TextBox>(field).IsEnabled = Get<Button>(button).IsEnabled = true;
        Get<Button>(button).Content = screen == "token" ? "Подключить" : "Повторить";
        Get<TextBox>(field).Focus();
    }

    static void Plain(string screen, string title, string text)
    {
        Get<TextBlock>("PlainTitle").Text = title;
        Get<TextBlock>("PlainText").Text = text;
        Get<Button>("PlainButton").Content = screen == "error" ? "Закрыть" : "Открыть бота";
        Visible("PlainButton", screen != "wait" && screen != "install");
        Visible("Progress", screen == "wait" || screen == "install");
        Visible("Percent", screen == "install");
        Visible("StartLine", screen == "work");
        Visible("NameLine", screen == "work");
        Visible("CodeLine", screen == "owner");
        if (shown != screen) Part(0);
        Switch(screen, "PlainScreen");
    }

    static void Answer(string field, string button)
    {
        if (!Get<Button>(button).IsEnabled) return;
        Get<TextBox>(field).IsEnabled = Get<Button>(button).IsEnabled = false;
        Get<Button>(button).Content = "Проверяю…";
        string text = Get<TextBox>(field).Text.Replace("\r", " ").Replace("\n", " ").Trim();
        try { answers.WriteLine(text); } catch (IOException) { }
    }

    static void OpenInstalled()
    {
        Process.Start(new ProcessStartInfo(Home + "Запуск.exe") { WorkingDirectory = Home, UseShellExecute = false });
    }

    static void Install()
    {
        try
        {
            Unpack();
            Shortcuts();
            File.WriteAllText(Home + @"program\installed", "");
            OpenInstalled();
            Thread.Sleep(1500);
            window.Dispatcher.BeginInvoke(new Action(window.Close));
        }
        catch (Exception error)
        {
            Try(delegate
            {
                Directory.CreateDirectory(Home + "data");
                File.WriteAllText(Home + @"data\install.log", error.ToString());
            });
            string text = error is IOException || error is UnauthorizedAccessException
                ? "Проверь, есть ли на диске 1 ГБ свободного места, и не мешает ли антивирус" : error.Message;
            window.Dispatcher.BeginInvoke(new Action(delegate { Plain("error", "Не установилось", text); }));
        }
    }

    static void Unpack()
    {
        int next = -1, done = 0, shownPart = -1;
        Exception failure = null;
        var workers = Enumerable.Range(0, 6).Select(_ => new Thread(delegate ()
        {
            try
            {
                using (var archive = new ZipArchive(Resource("payload.zip"), ZipArchiveMode.Read))
                {
                    int index, count = archive.Entries.Count;
                    while (failure == null && (index = Interlocked.Increment(ref next)) < count)
                    {
                        var entry = archive.Entries[index];
                        string target = Path.GetFullPath(Home + entry.FullName.Substring(entry.FullName.IndexOf('/') + 1));
                        if (!target.StartsWith(Home, StringComparison.OrdinalIgnoreCase)) throw new IOException(entry.FullName);
                        Write(entry, target);
                        int part = Interlocked.Increment(ref done) * 100 / count;
                        if (Interlocked.Exchange(ref shownPart, part) == part) continue;
                        window.Dispatcher.BeginInvoke(new Action(delegate { Part(part); }));
                    }
                }
            }
            catch (Exception error) { failure = error; }
        }) { IsBackground = true }).ToList();
        workers.ForEach(worker => worker.Start());
        workers.ForEach(worker => worker.Join());
        if (failure != null) throw failure;
    }

    static void Write(ZipArchiveEntry entry, string target)
    {
        for (int attempt = 1; ; attempt++)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                using (var source = entry.Open())
                using (var output = File.Create(target)) source.CopyTo(output, 1 << 16);
                return;
            }
            catch (Exception error)
            {
                if (attempt == 10 || !(error is IOException || error is UnauthorizedAccessException)) throw;
                Thread.Sleep(300);
            }
        }
    }

    static string[] ShortcutPaths()
    {
        return new[] { Environment.SpecialFolder.DesktopDirectory, Environment.SpecialFolder.Programs }
            .Select(folder => Path.Combine(Environment.GetFolderPath(folder), Name + ".lnk")).ToArray();
    }

    static void Try(Action action)
    {
        try { action(); }
        catch (Exception error)
        {
            string line = DateTime.Now.ToString("dd.MM.yyyy HH:mm:ss ") + error.GetType().Name + ": " + error.Message + Environment.NewLine;
            try { File.AppendAllText((Resource("payload.zip") != null ? Home : Root) + @"data\logs\window.log", line); } catch (Exception) { }
        }
    }

    static void Shortcuts()
    {
        foreach (var path in ShortcutPaths()) Try(delegate
        {
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            dynamic link = shell.CreateShortcut(path);
            link.TargetPath = Home + "Запуск.exe";
            link.WorkingDirectory = Home;
            link.Save();
        });
        Try(delegate
        {
            using (var key = Registry.CurrentUser.CreateSubKey(RemoveKey))
            {
                key.SetValue("DisplayName", Name);
                key.SetValue("DisplayIcon", Home + "Запуск.exe");
                key.SetValue("Publisher", Name);
                key.SetValue("InstallLocation", Home);
                key.SetValue("UninstallString", "\"" + Home + "Запуск.exe\" --remove");
                key.SetValue("NoModify", 1);
                key.SetValue("NoRepair", 1);
            }
        });
    }

    static bool Sure()
    {
        return Root.Equals(Home, StringComparison.OrdinalIgnoreCase) && File.Exists(Home + @"program\installed") && MessageBox.Show(
            "Удалить бота вместе с настройками, заказами и плагинами? Вернуть их будет нельзя.\n\nКупленные плагины останутся у тебя на сайте.",
            Name, MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No) == MessageBoxResult.Yes;
    }

    static void Remove()
    {
        AutoStart(false);
        Try(delegate { File.WriteAllText(Home + @"data\stop", ""); });
        for (int i = 0; i < StopSeconds && !Free(Home + @"data\lock"); i++) Thread.Sleep(1000);
        foreach (var path in ShortcutPaths()) Try(delegate { File.Delete(path); });
        Try(delegate { Registry.CurrentUser.DeleteSubKey(RemoveKey, false); });
        Process.Start(new ProcessStartInfo("cmd.exe", "/c ping -n 4 127.0.0.1 >nul & rmdir /s /q \"" + Home.TrimEnd('\\') + "\"")
        {
            WorkingDirectory = Path.GetTempPath(), UseShellExecute = false, CreateNoWindow = true
        });
    }

    static bool Free(string path)
    {
        try
        {
            if (!File.Exists(path)) return true;
            using (var stream = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite))
            {
                stream.Lock(0, 1);
                stream.Unlock(0, 1);
            }
            return true;
        }
        catch (IOException) { return false; }
    }

    static bool IsServer()
    {
        if (SystemParameters.IsRemoteSession) return true;
        using (var key = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion"))
            return key != null && (key.GetValue("InstallationType") as string ?? "").StartsWith("Server");
    }

    static void FirstAutoStart()
    {
        string file = Path.Combine(Root, @"data\autostart");
        if (!File.Exists(file)) AutoStart(true);
        Get<CheckBox>("AutoStart").IsChecked = File.Exists(file) && File.ReadAllText(file) == "1";
    }

    static void AutoStart(bool on)
    {
        bool done = (IsServer() || !on && HasTask()) && Task(on);
        Try(delegate
        {
            using (var key = Registry.CurrentUser.CreateSubKey(RunKey))
            {
                if (on && !done) key.SetValue(Name, "\"" + Me + "\" --minimized");
                else key.DeleteValue(Name, false);
            }
            done = true;
        });
        Try(delegate { File.WriteAllText(Path.Combine(Root, @"data\autostart"), on && done ? "1" : "0"); });
        if (window != null) Get<CheckBox>("AutoStart").IsChecked = on && done;
    }

    static bool HasTask()
    {
        try
        {
            var process = Process.Start(new ProcessStartInfo("schtasks.exe", "/query /tn " + Name) { UseShellExecute = false, CreateNoWindow = true });
            process.WaitForExit();
            return process.ExitCode == 0;
        }
        catch (System.ComponentModel.Win32Exception) { return false; }
    }

    static bool Task(bool on)
    {
        string file = Path.Combine(Root, @"data\task.xml"), arguments = "/delete /f /tn " + Name;
        if (on)
        {
            File.WriteAllText(file, TaskXml(), Encoding.Unicode);
            arguments = "/create /f /tn " + Name + " /xml \"" + file + "\"";
        }
        try
        {
            var process = Process.Start(new ProcessStartInfo("schtasks.exe", arguments) { UseShellExecute = true, Verb = "runas", WindowStyle = ProcessWindowStyle.Hidden });
            process.WaitForExit();
            return process.ExitCode == 0;
        }
        catch (System.ComponentModel.Win32Exception) { return false; }
        finally { File.Delete(file); }
    }

    static string TaskXml()
    {
        return "<?xml version=\"1.0\" encoding=\"UTF-16\"?><Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">"
            + "<Triggers><BootTrigger><Enabled>true</Enabled></BootTrigger></Triggers>"
            + "<Principals><Principal id=\"Author\"><UserId>" + WindowsIdentity.GetCurrent().User.Value + "</UserId>"
            + "<LogonType>S4U</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>"
            + "<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
            + "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT0S</ExecutionTimeLimit>"
            + "<RestartOnFailure><Interval>PT1M</Interval><Count>5</Count></RestartOnFailure></Settings>"
            + "<Actions Context=\"Author\"><Exec><Command>" + SecurityElement.Escape(Path.Combine(Root, @"program\python\python.exe")) + "</Command>"
            + "<Arguments>-s -X utf8 \"" + SecurityElement.Escape(Path.Combine(Root, @"program\start.py")) + "\" --background</Arguments>"
            + "<WorkingDirectory>" + SecurityElement.Escape(Root) + "</WorkingDirectory></Exec></Actions></Task>";
    }

    static void Open(string address)
    {
        if (address == null || !address.StartsWith("https://t.me/")) return;
        try { Process.Start(new ProcessStartInfo(address) { UseShellExecute = true }); } catch (Exception) { Copy(address, null); }
    }

    static void Copy(string text, string name)
    {
        try { Clipboard.SetDataObject(text, true); } catch (ExternalException) { return; }
        if (name == null) return;
        var button = Get<Button>(name);
        button.Content = "Готово";
        var back = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2) };
        back.Tick += delegate { button.Content = "Скопировать"; back.Stop(); };
        back.Start();
    }

    static void Paste(TextBox field)
    {
        try { if (Clipboard.ContainsText()) field.Text = Clipboard.GetText().Trim(); } catch (ExternalException) { }
        field.Focus();
        field.CaretIndex = field.Text.Length;
    }
}
