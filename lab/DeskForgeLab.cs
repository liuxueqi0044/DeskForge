// Local-only WPF target. Both roles run in their own process. No network or file I/O.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;

sealed class Lab : Window {
    readonly StackPanel body = new StackPanel { Margin = new Thickness(22,16,22,18) };
    readonly Dictionary<string, TextBox> boxes = new Dictionary<string,TextBox>();
    static Brush ColorOf(string s) { return (Brush)new BrushConverter().ConvertFromString(s); }

    void Label(string s, double size=13, string color="#496578") {
        body.Children.Add(new TextBlock { Text=s, FontSize=size, Foreground=ColorOf(color),
            FontWeight=size>17 ? FontWeights.Bold : FontWeights.Normal,
            TextWrapping=TextWrapping.Wrap, Margin=new Thickness(0,5,0,4) });
    }
    TextBox Field(string id, string label, string value="", bool editable=false, int height=31) {
        Label(label);
        var box=new TextBox { Text=value, IsReadOnly=!editable, IsTabStop=editable, Height=height,
            VerticalContentAlignment=VerticalAlignment.Center, TextWrapping=TextWrapping.Wrap,
            Background=ColorOf(editable ? "#FFFFFF" : "#E8F0F5"), BorderBrush=ColorOf("#C9D9E3"),
            Padding=new Thickness(7,2,7,2), Margin=new Thickness(0,0,0,3), FontSize=14 };
        AutomationProperties.SetAutomationId(box,id);
        AutomationProperties.SetName(box,label);
        boxes.Add(id, box);
        body.Children.Add(box);
        return box;
    }
    WrapPanel Row() {
        var row=new WrapPanel { Margin=new Thickness(0,6,0,4) };
        body.Children.Add(row); return row;
    }
    void ActionButton(Panel row, string id, string label, Action fn, bool primary=false) {
        var button=new Button { Content=label, Cursor=System.Windows.Input.Cursors.Hand,
            Padding=new Thickness(11,6,11,6), BorderThickness=new Thickness(0),
            Foreground=primary ? Brushes.White : ColorOf("#14505B"),
            Background=ColorOf(primary ? "#047B71" : "#D9EBEA"),
            Margin=new Thickness(0,1,7,3), FontSize=13 };
        AutomationProperties.SetAutomationId(button,id);
        if(id=="send") { button.IsHitTestVisible=false; button.Focusable=false; button.Opacity=0.65; }
        button.Click+=delegate { fn(); };
        row.Children.Add(button);
    }
    void Chat() {
        Label("01   /   客户会话",23,"#143448");
        Label("仅使用本机测试数据。修改消息后，观察右侧的查询和下方草稿。");
        Field("account","当前账号","shop-demo");
        Field("customer","客户标识","C017");
        var msg=Field("message","客户最新消息（可编辑）","请查订单 A 的物流",true);
        var row=Row();
        ActionButton(row,"correct","改查订单 B",() => msg.Text="改一下，请查订单 B 的物流");
        ActionButton(row,"add","再问改址",() => {if(!msg.Text.Contains("改址"))msg.Text+="，能否改址？";});
        ActionButton(row,"withdraw","撤回改址",() => msg.Text=msg.Text.Replace("，能否改址？",""));
        var draft=Field("draft","回复草稿（手动编辑后由你接管）","",true,68);
        var status=Field("status","任务状态","等待任务",true);
        row=Row();
        var approveRow=row;
        var token=Field("approval","本次本地确认","未确认");
        var receipt=Field("receipt","最近一次模拟回执","无");
        ActionButton(approveRow,"approve","确认当前草稿",() => {
            if(draft.Text.Length>0) token.Text=Guid.NewGuid().ToString("N");
        },true);
        ActionButton(approveRow,"send","运行时模拟提交",() => {
            if(token.Text.Length!=32 || draft.Text.Length==0)return;
            receipt.Text=token.Text;
            token.Text="未确认";
            status.Text="仅已在演练窗口记录，未发送至外部";
        });
        ActionButton(approveRow,"stop","结束演练",Close);
        foreach(var b in new[]{msg,draft,boxes["account"],boxes["customer"]})
            b.TextChanged+=delegate { token.Text="未确认"; };
    }
    void Orders() {
        Label("02   /   订单查询",23,"#143448");
        Label("独立的本机订单应用。每次查询故意延迟，便于观察消息更正。");
        Field("account","当前账号","shop-demo");
        var key=Field("query","订单编号","",true);
        var row=Row();
        var result=Field("result","查询结果（编号、归属、物流、改址条件）","尚未查询",false,58);
        var count=Field("count","已查询次数","0");
        var timer=new DispatcherTimer { Interval=TimeSpan.FromMilliseconds(620) };
        string current="";
        timer.Tick+=delegate {
            timer.Stop();
            result.Text=current=="A" ? "A|C017|已出库|暂不支持改址" :
                current=="B" ? "B|C017|正在打包|可申请改址" :
                current=="C" ? "C|C090|已签收|暂不支持改址" : "无此订单";
        };
        ActionButton(row,"lookup","查询订单",() => {
            timer.Stop(); current=key.Text; result.Text="查询中";
            count.Text=(int.Parse(count.Text)+1).ToString(); timer.Start();
        },true);
        Label("如何试用",18,"#143448");
        Label("在左侧选择「改查订单 B」。即使订单 A 的结果更晚返回，草稿也应使用 B 的物流状态。");
        Label("选择「再问改址」或「撤回改址」。只调整回复内容，仍有效的物流查询可以复用。");
        Label("选择「确认当前草稿」后，运行时会在测试窗口内模拟提交。关闭任一窗口即可退出。按 Ctrl + Alt + Esc 可锁定后续写入。");
        Label("测试边界",18,"#143448");
        Label("订单 C 属于其他客户。手动把问题改为查询 C，系统应拒绝生成包含其信息的回复。");
    }
    Lab(bool chat,bool quiet) {
        Title=chat ? "DeskForge · 客户会话" : "DeskForge · 订单查询";
        FontFamily=new FontFamily("Microsoft YaHei UI");
        Foreground=ColorOf("#142F48"); Background=ColorOf("#F7FAFC");
        var area=SystemParameters.WorkArea;
        Width=Math.Max(350,Math.Min(470,area.Width/2-16)); Height=Math.Min(760,area.Height-26);
        WindowStartupLocation=WindowStartupLocation.Manual; ShowActivated=false;
        Left=quiet ? -20000 : area.Left+area.Width/2+(chat ? -Width-6 : 6);
        Top=quiet ? -20000 : area.Top+(area.Height-Height)/2;
        if(quiet) { ShowInTaskbar=false; Opacity=0; }
        Content=new ScrollViewer { Content=body, VerticalScrollBarVisibility=ScrollBarVisibility.Auto };
        if(chat)Chat();else Orders();
        Loaded+=delegate {
            Console.WriteLine(new WindowInteropHelper(this).Handle.ToInt64()); Console.Out.Flush();
            if (Console.IsInputRedirected) System.Threading.ThreadPool.QueueUserWorkItem(delegate {
                Console.ReadLine();
                if (!Dispatcher.HasShutdownStarted) Dispatcher.BeginInvoke(new Action(Close));
            });
        };
    }
    [STAThread]
    public static void Main(string[] args) {
        var app=new Application();
        app.Run(new Lab(args.Contains("chat"),args.Contains("--quiet")));
    }
}
