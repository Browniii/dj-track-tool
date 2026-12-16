// DJ Track Tool.exe: the app's own window. Starts the server inside WSL without a console,
// shows it in WebView2 (the Edge engine that comes with Windows), and runs setup when needed.
// Written for the C# 5 compiler that is part of every Windows, see build.ps1.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("DJ Track Tool")]
[assembly: AssemblyProduct("DJ Track Tool")]
[assembly: AssemblyVersion("1.0.0.0")]

static class Program
{
    public static readonly string Data = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "DJ Track Tool");

    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr window, int how);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

    [STAThread]
    static void Main()
    {
        bool first;
        using (new Mutex(true, "DJTrackTool.Window", out first))
        {
            if (!first) { ShowRunning(); return; }
            AppDomain.CurrentDomain.AssemblyResolve += Embedded;
            SetProcessDPIAware();
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Start();
        }
    }

    // separate method: WebView2 types may only be touched after AssemblyResolve is set
    static void Start()
    {
        try
        {
            Directory.CreateDirectory(Data);
            try { File.Delete(Application.ExecutablePath + ".old"); }      // left by an update while the app was open
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            string loader = Path.Combine(Data, "WebView2Loader.dll");
            byte[] bytes = Resource("WebView2Loader.dll");
            if (!File.Exists(loader) || new FileInfo(loader).Length != bytes.Length) File.WriteAllBytes(loader, bytes);
            CoreWebView2Environment.SetLoaderDllFolderPath(Data);
            Application.Run(new MainWindow());
        }
        catch (Exception e)
        {
            MessageBox.Show(e.Message, "DJ Track Tool", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    static void ShowRunning()
    {
        Process me = Process.GetCurrentProcess();
        foreach (Process p in Process.GetProcessesByName(me.ProcessName))
        {
            if (p.Id == me.Id || p.MainWindowHandle == IntPtr.Zero) continue;
            if (IsIconic(p.MainWindowHandle)) ShowWindow(p.MainWindowHandle, 9);
            SetForegroundWindow(p.MainWindowHandle);
        }
    }

    public static byte[] Resource(string name)
    {
        using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
        using (MemoryStream m = new MemoryStream())
        {
            if (s == null) return new byte[0];
            s.CopyTo(m);
            return m.ToArray();
        }
    }

    static Assembly Embedded(object sender, ResolveEventArgs e)
    {
        byte[] dll = Resource(new AssemblyName(e.Name).Name + ".dll");
        return dll.Length == 0 ? null : Assembly.Load(dll);
    }
}

class MainWindow : Form
{
    // not "localhost": Windows tries that over IPv6 first and wastes 2 seconds on it
    const string Address = "http://127.0.0.1:8765/";
    static readonly Color Ground = Color.FromArgb(14, 16, 38);
    static readonly string Project = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');

    readonly WebView2 view = new WebView2();
    readonly Label message = new Label();
    readonly Button action = new Button();
    Process server;
    string serverSaid = "";

    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr window, int what, ref int value, int size);

    public MainWindow()
    {
        Text = "DJ Track Tool";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Ground;
        ForeColor = Color.White;
        AutoScaleMode = AutoScaleMode.None;
        Font = new Font("Segoe UI", 12f);
        float scale;
        using (Graphics g = CreateGraphics()) scale = g.DpiX / 96f;
        Rectangle screen = Screen.PrimaryScreen.WorkingArea;
        Size = new Size(Math.Min(screen.Width, (int)(1480 * scale)), Math.Min(screen.Height, (int)(940 * scale)));
        MinimumSize = new Size((int)(560 * scale), (int)(560 * scale));
        StartPosition = FormStartPosition.CenterScreen;

        message.Dock = DockStyle.Fill;
        message.TextAlign = ContentAlignment.MiddleCenter;
        message.Padding = new Padding((int)(40 * scale));
        action.Visible = false;
        action.Size = new Size((int)(220 * scale), (int)(46 * scale));
        action.FlatStyle = FlatStyle.Flat;
        action.BackColor = Color.White;
        action.ForeColor = Ground;
        view.Dock = DockStyle.Fill;
        view.Visible = false;
        view.DefaultBackgroundColor = Ground;
        Controls.Add(action);
        Controls.Add(view);
        Controls.Add(message);
        Resize += delegate { PlaceButton(); };
        Shown += async delegate { await Open(); };
        FormClosed += delegate { StopServer(); };
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        int dark = 1;
        DwmSetWindowAttribute(Handle, 20, ref dark, 4);      // dark title bar
    }

    void PlaceButton()
    {
        action.Location = new Point((ClientSize.Width - action.Width) / 2, ClientSize.Height / 2 + action.Height * 3);
    }

    void Say(string text) { message.Text = text; }

    EventHandler pending;
    void Offer(string text, string label, EventHandler click)
    {
        view.Visible = false;
        Say(text);
        if (pending != null) action.Click -= pending;
        pending = delegate(object s, EventArgs e) { action.Visible = false; click(s, e); };
        action.Click += pending;
        action.Text = label;
        PlaceButton();
        action.Visible = true;
        action.BringToFront();
    }

    async Task Open()
    {
        try
        {
            Say("Starting");
            string state = await Task.Run(() => Ping());
            if (state.Contains("\"djtool\"") && !state.Contains("\"started\""))
                await Task.Run(() => EndOldServer());            // from before it could stop or update itself
            if (!await Task.Run(() => Running()))
            {
                if (!await Task.Run(() => Installed())) { OfferSetup(); return; }
                StartServer();
                DateTime end = DateTime.Now.AddSeconds(90);
                while (!await Task.Run(() => Running()))
                {
                    if (server.HasExited || DateTime.Now > end)
                    {
                        string[] said = serverSaid.Trim().Split('\n');         // the last line says what went wrong
                        Offer("The app didn't start.\n\n" + said[said.Length - 1].Trim(), "Try again", async delegate { await Open(); });
                        return;
                    }
                    await Task.Delay(250);
                }
            }
            await ShowPage();
        }
        catch (Exception e)
        {
            Offer(e.Message, "Try again", async delegate { await Open(); });
        }
    }

    async Task ShowPage()
    {
        if (view.CoreWebView2 == null)
        {
            CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(Program.Data, "WebView"));
            await view.EnsureCoreWebView2Async(env);
            CoreWebView2 web = view.CoreWebView2;
            web.Settings.IsStatusBarEnabled = false;
            web.Settings.IsZoomControlEnabled = false;
            web.Settings.IsPasswordAutosaveEnabled = false;
            web.Settings.IsGeneralAutofillEnabled = false;
            web.DocumentTitleChanged += delegate { Text = web.DocumentTitle; };
            // only the app itself belongs in this window
            web.NavigationStarting += delegate(object s, CoreWebView2NavigationStartingEventArgs e)
            {
                if (!e.Uri.StartsWith(Address, StringComparison.OrdinalIgnoreCase)) e.Cancel = true;
            };
            web.NewWindowRequested += delegate(object s, CoreWebView2NewWindowRequestedEventArgs e) { e.Handled = true; };
            web.NavigationCompleted += delegate(object s, CoreWebView2NavigationCompletedEventArgs e)
            {
                if (e.IsSuccess) { view.Visible = true; view.Focus(); }
                else if (e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
                    Offer("The app stopped.", "Start it again", async delegate { await Open(); });
            };
        }
        view.CoreWebView2.Navigate(Address);
    }

    // ---- the part inside WSL -------------------------------------------------
    static string Distro()
    {
        string file = Path.Combine(Project, "wsl-distro.txt");
        return File.Exists(file) ? File.ReadAllText(file).Trim() : "";
    }

    static ProcessStartInfo Wsl(string command)
    {
        ProcessStartInfo info = new ProcessStartInfo("wsl.exe",
            "-d " + Distro() + " --cd \"" + Project + "\\.\" -e bash " + command);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        return info;
    }

    static bool Installed()
    {
        if (Distro() == "") return false;
        using (Process p = Process.Start(Wsl("-c \"test -x ~/.djtool/venv/bin/python\"")))
        {
            return p.WaitForExit(60000) && p.ExitCode == 0;
        }
    }

    static bool Running() { return Ping().Contains("\"djtool\""); }
    static string Ping() { return Ask("api/ping", false); }

    /// The server's answer, "" when there is none.
    static string Ask(string path, bool post)
    {
        try
        {
            HttpWebRequest r = (HttpWebRequest)WebRequest.Create(Address + path);
            r.Timeout = post ? 4000 : 1500;
            r.Proxy = null;
            if (post)
            {
                r.Method = "POST";
                r.ContentLength = 0;
                r.Headers["X-App-Window"] = "1";
            }
            using (WebResponse answer = r.GetResponse())
            using (StreamReader s = new StreamReader(answer.GetResponseStream()))
                return s.ReadToEnd();
        }
        catch (WebException) { return ""; }
        catch (IOException) { return ""; }
    }

    /// Closing the window ends the whole app. Unfinished work goes on the next time it's opened.
    static void StopServer()
    {
        if (Ask("api/quit", true) == "" && Running()) EndOldServer();
    }

    /// Ends the server this window starts, and no other.
    static void EndOldServer()
    {
        using (Process p = Process.Start(Wsl("-c \"pkill -TERM -f '^[^ ]*python -m djtool ui --no-open$'\""))) p.WaitForExit(10000);
        for (int i = 0; i < 40 && Running(); i++) Thread.Sleep(250);
    }

    void StartServer()
    {
        serverSaid = "";
        ProcessStartInfo info = Wsl("./run.sh ui --no-open");
        info.RedirectStandardOutput = info.RedirectStandardError = true;
        info.StandardOutputEncoding = info.StandardErrorEncoding = System.Text.Encoding.UTF8;
        server = new Process();
        server.StartInfo = info;
        DataReceivedEventHandler hear = delegate(object s, DataReceivedEventArgs e)
        {
            if (e.Data != null && serverSaid.Length < 20000) serverSaid += e.Data.Replace("\0", "") + "\n";
        };
        server.OutputDataReceived += hear;
        server.ErrorDataReceived += hear;
        server.Start();
        server.BeginOutputReadLine();
        server.BeginErrorReadLine();
    }

    // ---- first run -------------------------------------------------------------
    void OfferSetup()
    {
        if (!File.Exists(Path.Combine(Project, "Setup.bat")))
        {
            Say("Keep this file in the DJ Track Tool folder, next to Setup.bat.");
            return;
        }
        Offer("The analysis tools aren't installed yet.\nThis downloads several GB and can take a while.", "Install", async delegate
        {
            Say("Installing. The other window shows the progress.");
            ProcessStartInfo info = new ProcessStartInfo("powershell.exe",
                "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(Project, "setup", "setup-windows.ps1") + "\"");
            info.UseShellExecute = false;
            int code = await Task.Run(() => { using (Process p = Process.Start(info)) { p.WaitForExit(); return p.ExitCode; } });
            if (code == 3010) Say("Restart Windows, then open DJ Track Tool again to finish.");
            else await Open();
        });
    }
}
