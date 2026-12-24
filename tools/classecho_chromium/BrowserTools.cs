using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Ink;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace ClassEcho {
internal sealed partial class StudyBrowser {
    Border Side(Sheet t){return t.Float==null?tools:t.Float.Tools;}
    void Toggle(string mode){Toggle(active,mode);}
    void Toggle(Sheet t,string mode){
        if(!Ready || !Displayed(t))return;
        t.Mode=t.Mode==mode?"":mode;RenderTools(t);
        if(t.Mode!="")RevealPanel(Side(t));
    }
    void CloseTools(){if(active!=null){active.Mode="";RenderTools(active);}}
    static TextBlock Label(string text){
        var block=UI.T(text,13,"#435B51");
        block.TextWrapping=TextWrapping.Wrap;block.Margin=new Thickness(0,5,0,6);
        return block;
    }
    void RenderTools(){RenderTools(active);}
    void RenderTools(Sheet t){
        if(!Displayed(t))return;
        var tools=Side(t);
        if(t.Mode==""){tools.Child=null;tools.Visibility=Visibility.Collapsed;return;}
        tools.Visibility=Visibility.Visible;
        tools.Child=null;
        var panel=new DockPanel();
        var top=new DockPanel{Margin=new Thickness(0,0,0,9)};
        UI.Dock(top,Tool(IconKind.CrossCircle,"关闭侧栏",()=>{t.Mode="";RenderTools(t);}),Dock.Right);
        if(t.Mode=="chat"){
            var clear=Tool(IconKind.Delete,"清空当前对话",()=>{ResetQuestion(t);});
            clear.IsEnabled=t.Study.Work==null && t.Study.Dialog.Count>0;
            UI.Dock(top,clear,Dock.Right);
        }
        var head=UI.T(t.Mode=="chat"?"网页助手":t.Mode=="ink"?"书写板":"浏览器设置",16,"#182923");
        head.FontWeight=FontWeights.SemiBold;head.VerticalAlignment=VerticalAlignment.Center;
        top.Children.Add(head);UI.Dock(panel,top,Dock.Top);tools.Child=panel;
        if(t.Mode=="ink")InkPanel(t,panel);
        else if(t.Mode=="settings")Preferences(panel);
        else ChatPanel(t,panel);
    }
    void Preferences(DockPanel panel){
        var stack=new StackPanel();panel.Children.Add(new ScrollViewer{Content=stack,VerticalScrollBarVisibility=ScrollBarVisibility.Auto});
        stack.Children.Add(Label("新标签页"));
        var choice=new ComboBox{ItemsSource=new[]{"百度","必应 · 简洁版","自定义 · 仅本次登录"},
            SelectedIndex=homepage==Baidu?0:homepage==Bing?1:2,MinHeight=38};
        AutomationProperties.SetName(choice,"选择新标签页");
        var status=Label("当前 · "+homepage);
        var custom=new DockPanel{Margin=new Thickness(0,8,0,0),Visibility=choice.SelectedIndex==2?Visibility.Visible:Visibility.Collapsed};
        var url=new TextBox{Text=choice.SelectedIndex==2?homepage:"",MaxLength=2048,MinHeight=36,VerticalContentAlignment=VerticalAlignment.Center};
        AutomationProperties.SetName(url,"自定义首页网址");
        Action apply=()=>{
            Uri result;
            if(!Uri.TryCreate(url.Text.Trim(),UriKind.Absolute,out result) || !Allowed(result)){
                status.Text="请输入完整的 http 或 https 网址";url.Focus();return;
            }
            homepage=result.AbsoluteUri;status.Text="本次登录 · "+homepage;
        };
        url.PreviewKeyDown+=(s,e)=>{if(e.Key==Key.Enter){e.Handled=true;apply();}};
        url.TextChanged+=(s,e)=>status.Text="待应用 · 退出账号后恢复默认设置";
        UI.Dock(custom,Small("应用","本次登录使用此地址",apply),Dock.Right);
        custom.Children.Add(url);
        choice.SelectionChanged+=(s,e)=>{
            custom.Visibility=choice.SelectedIndex==2?Visibility.Visible:Visibility.Collapsed;
            if(choice.SelectedIndex==2){status.Text="输入网址后点「应用」";url.Focus();return;}
            homepage=choice.SelectedIndex==0?Baidu:Bing;
            try{
                File.WriteAllText(Path.Combine(Home,"newtab"),homepage==Baidu?"baidu":"bing");
                status.Text="已保存 · "+homepage;
            }catch(Exception){status.Text="仅本次生效，无法保存设置";}
        };
        stack.Children.Add(choice);stack.Children.Add(custom);stack.Children.Add(status);
        WindowPreferences(stack);
        stack.Children.Add(Label("Ctrl+T   新标签      Ctrl+W   关闭\nCtrl+L   地址栏      Ctrl+Tab   切换"));
    }
    static void UndoInk(Sheet t){
        if(t.Undo.Count==0)return;
        int i=t.Undo.Count-1;
        var change=t.Undo[i];t.Undo.RemoveAt(i);t.Undoing=true;
        try{
            if(change.Added.Count>0)t.Paper.Strokes.Remove(change.Added);
            if(change.Removed.Count>0)t.Paper.Strokes.Add(change.Removed);
        }finally{t.Undoing=false;}
    }
    void InkPanel(Sheet t,DockPanel panel){
        var paper=t.Paper;
        var parent=paper.Parent as Panel;
        if(parent!=null)parent.Children.Remove(paper);
        var bar=Row();bar.Margin=new Thickness(0,0,0,8);
        if(paper.Tag==null){
            paper.Tag=true;
            paper.DefaultDrawingAttributes=new DrawingAttributes{Color=Color.FromRgb(24,41,35),Width=3,Height=3,FitToCurve=true};
            paper.Strokes.StrokesChanged+=(s,e)=>{
                if(t.Undoing)return;
                if(t.Undo.Count>=32)t.Undo.RemoveAt(0);
                t.Undo.Add(e);
            };
        }
        foreach(var pair in new[]{new[]{"墨黑","#182923"},new[]{"松绿","#1F6B52"},new[]{"朱红","#C43E3E"}}){
            var opt=pair;
            var pen=Tool(IconKind.Edit,opt[0]+"画笔",()=>{
                paper.EditingMode=InkCanvasEditingMode.Ink;
                paper.DefaultDrawingAttributes.Color=(Color)ColorConverter.ConvertFromString(opt[1]);
                t.Notice=opt[0]+"画笔";UpdateChrome(t);
            });
            pen.Foreground=UI.B(pair[1]);bar.Children.Add(pen);
        }
        bar.Children.Add(Tool(IconKind.Cut,"橡皮擦",()=>{paper.EditingMode=InkCanvasEditingMode.EraseByStroke;t.Notice="橡皮擦";UpdateChrome(t);}));
        bar.Children.Add(Tool(IconKind.Undo,"撤销上一笔",()=>UndoInk(t)));
        bar.Children.Add(Tool(IconKind.Delete,"清空画板，可撤销",()=>paper.Strokes.Clear()));
        bar.Children.Add(Tool(IconKind.Export,"复制画板图片",()=>{
            try{
                var picture=new System.Windows.Media.Imaging.RenderTargetBitmap((int)paper.ActualWidth,(int)paper.ActualHeight,96,96,PixelFormats.Pbgra32);
                picture.Render(paper);Clipboard.SetImage(picture);t.Notice="已复制画板图片";
            }catch(Exception){t.Notice="无法复制，请稍后重试";}
            UpdateChrome(t);
        }));
        UI.Dock(panel,bar,Dock.Top);
        UI.Dock(panel,Label("仅保留在本标签 · 关闭前可复制图片"),Dock.Bottom);
        panel.Children.Add(paper);
    }
    void ChatPanel(Sheet t,DockPanel panel){
        var a=t.Study;
        var composer=new StackPanel();
        var info=Label(a.Stage);
        AutomationProperties.SetLiveSetting(info,AutomationLiveSetting.Polite);
        if(a.Stage!="")composer.Children.Add(info);
        bool waiting=a.Work!=null;
        if(a.Confirm!=null){
            var confirm=a.Confirm;
            var clear=new CheckBox{Content="一并清理本次浏览缓存（所有标签）",IsChecked=a.ClearCache,
                Margin=new Thickness(0,3,0,8),ToolTip="仅清理此登录会话的网页磁盘缓存，保留登录状态"};
            clear.Click+=(s,e)=>a.ClearCache=clear.IsChecked==true;
            composer.Children.Add(clear);
            var confirmBar=Row();
            confirmBar.Children.Add(Small("直接回答","不刷新，使用已有内容",()=>confirm.TrySetResult(false)));
            confirmBar.Children.Add(Small("刷新本页","绕过缓存，重新加载此页",()=>confirm.TrySetResult(true),true));
            composer.Children.Add(confirmBar);
        }
        var entry=new TextBox{Text=t.Draft,MinHeight=65,MaxHeight=110,AcceptsReturn=true,TextWrapping=TextWrapping.Wrap,
            MaxLength=2000,IsReadOnly=waiting,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,Margin=new Thickness(0,7,0,7)};
        AutomationProperties.SetName(entry,"询问当前页面");
        var actions=new DockPanel();
        var button=Small(waiting?"停止":a.Stage!=""?"重试":"发送",waiting?"停止分析":"发送问题 · Ctrl+Enter",()=>{
            if(waiting){a.Cancel();RenderTools(t);}else Ask(t);
        },true);
        UI.Dock(actions,button,Dock.Right);
        var image=new CheckBox{Content="附当前画面",IsChecked=a.Picture,IsEnabled=!waiting,VerticalAlignment=VerticalAlignment.Center,
            ToolTip="额外上传当前标签可见画面，请先确认没有敏感信息"};
        ToolTipService.SetInitialShowDelay(image,500);
        image.Click+=(s,e)=>a.Picture=image.IsChecked==true;
        actions.Children.Add(image);
        Action update=()=>button.IsEnabled=waiting || (!t.Loading && !t.Failed && !String.IsNullOrWhiteSpace(t.Draft));
        entry.TextChanged+=(s,e)=>{t.Draft=entry.Text;update();};
        update();
        entry.PreviewKeyDown+=(s,e)=>{
            if(e.Key==Key.Enter && Keyboard.Modifiers==ModifierKeys.Control && !waiting){e.Handled=true;Ask(t);}
        };
        entry.Visibility=a.Confirm==null?Visibility.Visible:Visibility.Collapsed;
        if(a.Confirm!=null)actions.Margin=new Thickness(0,6,0,0);
        if(!waiting && room!=null && room.CanQuotePage && Material(t.Url))
            composer.Children.Add(Small("引用到本课","仅预览当前课件可见文字，不带入聊天记录",()=>QuoteLesson(t)));
        composer.Children.Add(entry);composer.Children.Add(actions);
        UI.Dock(panel,composer,Dock.Bottom);
        var source=Label("本页 · "+t.Title);
        source.TextWrapping=TextWrapping.NoWrap;source.TextTrimming=TextTrimming.CharacterEllipsis;
        UI.Dock(panel,source,Dock.Top);
        var thread=new StackPanel();
        var scroll=new ScrollViewer{Content=thread,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled};
        if(a.Dialog.Count==0){
            var lead=UI.T("想了解这页的什么内容？",15,"#182923");
            lead.FontWeight=FontWeights.SemiBold;lead.TextWrapping=TextWrapping.Wrap;lead.Margin=new Thickness(0,14,0,5);
            thread.Children.Add(lead);
            thread.Children.Add(Label("发送时将本页可见文字交给平台 AI。需要时，助手可继续读取正文、页面结构和资源统计。"));
            foreach(var phrase in new[]{"总结本页要点","解释页面结构","分析加载情况"}){
                string prompt=phrase;
                var quick=Small(prompt,prompt,()=>{entry.Text=prompt;entry.Focus();entry.SelectAll();});
                quick.HorizontalAlignment=HorizontalAlignment.Left;quick.Margin=new Thickness(0,5,0,0);thread.Children.Add(quick);
            }
        }
        foreach(var row in a.Dialog){
            var q=Label(row.Question);
            q.Foreground=UI.B("#154D3A");q.FontWeight=FontWeights.SemiBold;
            thread.Children.Add(new Border{Child=q,CornerRadius=new CornerRadius(10),Background=UI.B("#E3F1EA"),
                Padding=new Thickness(10,4,10,4),Margin=new Thickness(15,9,4,5)});
            if(row.Steps.Count>0){
                var steps=new StackPanel{Visibility=Visibility.Collapsed};
                var expand=Small("处理记录 · "+row.Steps.Count+" 步","展开或收起本题记录",()=>{
                    steps.Visibility=steps.Visibility==Visibility.Visible?Visibility.Collapsed:Visibility.Visible;
                });
                expand.HorizontalAlignment=HorizontalAlignment.Left;
                foreach(string detail in row.Steps)steps.Children.Add(Label(detail));
                thread.Children.Add(expand);thread.Children.Add(steps);
            }
            if(!String.IsNullOrEmpty(row.Answer)){
                var answer=new TextBox{Text=row.Answer,IsReadOnly=true,TextWrapping=TextWrapping.Wrap,AcceptsReturn=true,
                    BorderThickness=new Thickness(0),Padding=new Thickness(9),Margin=new Thickness(0,4,5,8)};
                AutomationProperties.SetName(answer,"助手回复");
                thread.Children.Add(answer);
            }
        }
        panel.Children.Add(scroll);
        Dispatcher.BeginInvoke(DispatcherPriority.Loaded,new Action(()=>{
            if(!Ready || !Displayed(t) || Side(t).Child!=panel)return;
            scroll.ScrollToEnd();
            if(!waiting && (t.Float!=null?t.Float.Host.IsActive && !t.Float.Url.IsKeyboardFocused:IsActive && !typing)){entry.CaretIndex=entry.Text.Length;entry.Focus();}
        }));
    }
}
}
