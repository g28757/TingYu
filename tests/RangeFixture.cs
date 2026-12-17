// A synthetic text editor for a private, never-visible test desktop.
using System;
using System.Linq;
using System.Text;
using System.Windows.Forms;
using System.Diagnostics;
using System.Threading;

internal class RangeFixture {
    // Let the test change fields after the writer checks the caret but
    // before it can replace a selected suffix.
    sealed class SwitchOnSelection : TextBox {
        public Control NextField;
        protected override void WndProc(ref Message message) {
            base.WndProc(ref message);
            if (message.Msg == 0x00b1 && NextField != null) { // EM_SETSEL
                var next = NextField;
                NextField = null;
                next.Focus();
            }
        }
    }

    [STAThread]
    static void Main(string[] args) {
        if (!Console.IsInputRedirected || !Console.IsOutputRedirected) return;
        var form = new Form { Width = 630, Height = 280, ShowInTaskbar = false, Text = "TingYu fixture" };
        TextBoxBase editor = args[0] == "rich" ? (TextBoxBase)new RichTextBox() :
            new SwitchOnSelection { UseSystemPasswordChar = args[0] == "password" };
        var other = new TextBox { Top = 130, Width = 260 };
        editor.Width = 540;
        form.Controls.Add(editor);
        form.Controls.Add(other);
        form.Shown += delegate {
            form.Activate();
            editor.Focus();
            Action loop = delegate {
                string command;
                while ((command = Console.ReadLine()) != null && command != "QUIT") {
                    var values = command.Split(' ');
                    form.Invoke(new Action(delegate {
                        if (values[0] == "ADD") editor.SelectedText = Encoding.UTF8.GetString(Convert.FromBase64String(values[1]));
                        if (values[0] == "SELECT") editor.Select(int.Parse(values[1]), int.Parse(values[2]));
                        if (values[0] == "FOCUS") { form.Activate(); editor.Focus(); }
                        if (values[0] == "NEXT") other.Focus();
                        if (values[0] == "ARM") ((SwitchOnSelection)editor).NextField = other;
                        if (values[0] == "LOCK") editor.ReadOnly = true;
                        if (values[0] == "READ") {
                            Console.WriteLine("TEXT " + Convert.ToBase64String(Encoding.UTF8.GetBytes(editor.Text))
                                + " " + Convert.ToBase64String(Encoding.UTF8.GetBytes(other.Text))
                                + " " + editor.Focused);
                            Console.Out.Flush();
                            return;
                        }
                        Console.WriteLine(form.Handle.ToInt64() + " " + Process.GetCurrentProcess().Id + " " + editor.Handle.ToInt64() + " " + editor.Focused);
                        Console.Out.Flush();
                    }));
                }
                form.BeginInvoke(new Action(form.Close));
            };
            var reader = new Thread(new ThreadStart(loop));
            reader.IsBackground = true;
            reader.Start();
        };
        Application.Run(form);
    }
}
