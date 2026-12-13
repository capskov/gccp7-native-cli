using System;
using System.Linq;
using System.Text;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using Windows.Media.Ocr;
using Windows.Globalization;
using Windows.Graphics.Imaging;
using Windows.Storage.Streams;
using System.Runtime.InteropServices.ComTypes;
class NativePriceDownload {
 [StructLayout(LayoutKind.Sequential)] struct Rect { public int L,T,R,B; }
 [StructLayout(LayoutKind.Sequential)] struct Pt { public int X,Y; public Pt(int x,int y){X=x;Y=y;} }
 delegate bool WindowCallback(IntPtr h,IntPtr p);
 [DllImport("user32")] static extern bool SetProcessDPIAware();
 [DllImport("user32")] static extern bool GetWindowRect(IntPtr h,out Rect r);
 [DllImport("user32")] static extern IntPtr GetForegroundWindow();
 [DllImport("user32")] static extern bool SetForegroundWindow(IntPtr h);
 [DllImport("user32")] static extern bool IsWindowVisible(IntPtr h);
 [DllImport("user32",CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr h,StringBuilder s,int n);
 [DllImport("user32")] static extern bool EnumWindows(WindowCallback f,IntPtr p);
 [DllImport("user32")] static extern IntPtr WindowFromPoint(Pt p);
 [DllImport("user32")] static extern uint GetWindowThreadProcessId(IntPtr h,out uint p);
 [DllImport("user32")] static extern bool SetCursorPos(int x,int y);
 [DllImport("user32")] static extern void mouse_event(uint f,uint x,uint y,uint d,UIntPtr e);
 [DllImport("user32")] static extern int GetSystemMetrics(int n);
 static Process host;
 static IntPtr main;
 static Rectangle bounds;
 static OcrEngine ocr;
 static string step="validate";
 static string pf=Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
 static string cache=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),@"GrandSoft\CMJGB\jgb-main");
 static List<string> done=new List<string>();
 static Mutex gate;
 static uint Pid(IntPtr h){uint p;GetWindowThreadProcessId(h,out p);return p;}
 static bool IsJgb(IntPtr h){ try{using(var p=Process.GetProcessById((int)Pid(h))) return p.SessionId==host.SessionId && String.Equals(p.MainModule.FileName,Path.Combine(pf,@"广材助手\JGBView.exe"),StringComparison.OrdinalIgnoreCase);}catch{return false;} }
 static void Focus(){var fg=GetForegroundWindow();if(fg!=main && !IsJgb(fg)) throw new Exception("GCCP lost focus; stopped before input");}
 static Rectangle Frame(IntPtr h){Rect r;if(!GetWindowRect(h,out r)) return Rectangle.Empty;return Rectangle.FromLTRB(r.L,r.T,r.R,r.B);}
 static Rectangle Clip(Rectangle r){return Rectangle.Intersect(bounds,r);}
 static void Click(Point p,IntPtr expected,bool popup){
   Focus(); if(!bounds.Contains(p)) throw new Exception("Target outside GCCP window");
   var at=WindowFromPoint(new Pt(p.X,p.Y));
   if(popup ? (at!=expected || !IsJgb(at)) : (Pid(at)!=host.Id && !IsJgb(at))) throw new Exception("Visible control did not belong to the expected window");
   if(!SetCursorPos(p.X,p.Y)) throw new Exception("Unable to position pointer");
   mouse_event(2,0,0,0,UIntPtr.Zero);mouse_event(4,0,0,0,UIntPtr.Zero);
 }
 static T Wait<T>(Windows.Foundation.IAsyncOperation<T> op) {
   var until=DateTime.UtcNow.AddSeconds(7);
   while(op.Status==Windows.Foundation.AsyncStatus.Started){if(DateTime.UtcNow>until) throw new TimeoutException("OCR timeout");Thread.Sleep(15);}
   return op.GetResults();
 }
 static OcrResult Scan(Rectangle box, int zoom){
   Focus();box=Clip(box); if(box.Width<5 || box.Height<5) throw new Exception("Window not large enough");
   using(var raw=new Bitmap(box.Width,box.Height)) using(var g=Graphics.FromImage(raw))
   using(var scaled=new Bitmap(box.Width*zoom,box.Height*zoom)) using(var sg=Graphics.FromImage(scaled))
   using(var ms=new MemoryStream()) using(var rs=new InMemoryRandomAccessStream()){
     g.CopyFromScreen(box.Location,Point.Empty,box.Size);sg.InterpolationMode=InterpolationMode.HighQualityBicubic;
     sg.DrawImage(raw,0,0,scaled.Width,scaled.Height);scaled.Save(ms,System.Drawing.Imaging.ImageFormat.Bmp);
     using(var dw=new DataWriter(rs.GetOutputStreamAt(0))){dw.WriteBytes(ms.ToArray());Wait(dw.StoreAsync());dw.DetachStream();}
     rs.Seek(0);
     var dec=Wait(BitmapDecoder.CreateAsync(rs));using(var sw=Wait(dec.GetSoftwareBitmapAsync())) return Wait(ocr.RecognizeAsync(sw));
   }
 }
 static string Norm(string s){return Regex.Replace(s.Normalize(NormalizationForm.FormKC),@"\s+","");}
 static List<Point> Locate(Rectangle b,string pattern,int zoom=2){
   b=Clip(b); var ans=new List<Point>();
   foreach(var l in Scan(b,zoom).Lines) {
     string t=""; var starts=new List<int>();var ends=new List<int>();
     foreach(var w in l.Words){starts.Add(t.Length);t+=Norm(w.Text);ends.Add(t.Length);}
     foreach(Match m in Regex.Matches(t,pattern)){
       int i=ends.FindIndex(e=>e>m.Index),j=starts.FindLastIndex(s=>s<m.Index+m.Length);
       var a=l.Words[i].BoundingRect;var z=l.Words[j].BoundingRect;
       ans.Add(new Point(b.X+(int)((a.X+z.X+z.Width)/2/zoom),b.Y+(int)((a.Y+a.Height/2)/zoom)));
     }
   }
   return ans;
 }
 static Point? Find(Rectangle b,string pattern){
   var list=Locate(b,pattern); if(list.Count>1)throw new Exception("Ambiguous control: "+pattern);
   return list.Count==1?(Point?)list[0]:null;
 }
 static T Until<T>(Func<T> f,int sec) where T:class {
   var end=DateTime.UtcNow.AddSeconds(sec);do{var v=f();if(v!=null)return v;Thread.Sleep(180);}while(DateTime.UtcNow<end);
   throw new Exception("Could not verify "+step);
 }
 static Point Need(Rectangle b,string pattern,int sec=5){return (Point)Until<object>(()=>{var x=Find(b,pattern);return x.HasValue?(object)x.Value:null;},sec);}
 static IntPtr Popup(Point anchor){
   var result=new List<IntPtr>();
   EnumWindows((h,p)=>{if(IsWindowVisible(h)&&IsJgb(h)){var s=new StringBuilder(250);GetClassName(h,s,s.Capacity);
     var r=Frame(h);if(s.ToString().Contains("Popup") && r.Width>35 && r.Height>30 && Math.Abs(r.Top-anchor.Y)<60 && r.Left<anchor.X+55 && r.Right>anchor.X-55)result.Add(h);}
     return true;},IntPtr.Zero);
   if(result.Count>1) throw new Exception("Multiple Guangcai popups");return result.Count==1?result[0]:IntPtr.Zero;
 }
 static IntPtr NeedPopup(Point p){return (IntPtr)Until<object>(()=>{var h=Popup(p);return h==IntPtr.Zero?null:(object)h;},4);}
 static bool Ready(string dir,string kind){
   var f=Path.Combine(dir,"Material.dat");var c=Path.Combine(dir,"Chapter.dat");var s=Path.Combine(dir,"TableStructDefine.txt");
   try { var b=File.ReadAllBytes(c);return File.Exists(s)&&new FileInfo(f).Length>1024&&Encoding.UTF8.GetString(b).Contains(kind=="association"?"北京市建设工程招标投标和造价管理协会":kind=="construction"?"北京工程造价信息（建设工程）":"北京市公路工程指导价格");}catch(IOException){return false;}
 }
 static void Main(string[] args){
  Console.OutputEncoding=new UTF8Encoding(false);var json=new JavaScriptSerializer();
  try{
   if(args.Length!=3 || !Regex.IsMatch(args[0],@"^20\d\d-(0[1-9]|1[0-2])$"))throw new Exception("Usage: helper YYYY-MM GCCP_WINDOW_HANDLE association|construction|highway");
   var kind=args[2]; string label=kind=="association"?"京标价协":kind=="construction"?"房建":kind=="highway"?"公路":null; if(label==null)throw new Exception("Unsupported source");
   string year=args[0].Substring(0,4),month=args[0].Substring(5);
   string dir=Path.Combine(cache,"北京_XXJ_"+year+"_"+month+"月"+(kind=="association"?"京标价协":kind=="highway"?"公路":""));
   if(Ready(dir,kind)){Console.WriteLine(json.Serialize(new{status="already_local",period=args[0],package=dir}));return;}
   gate=new Mutex(false,@"Local\GCCP7.NativePriceDownload");
   if(!gate.WaitOne(0))throw new Exception("Another native price download is running");
   SetProcessDPIAware();main=new IntPtr(int.Parse(args[1]));host=Process.GetProcessById((int)Pid(main));
   if(host.MainWindowHandle!=main||host.ProcessName!="GBE64"||!host.MainModule.FileName.StartsWith(Path.Combine(pf,@"Glodon\GCCP\7.0-X64\"),StringComparison.OrdinalIgnoreCase))throw new Exception("Expected exact GCCP7 estimate window");
   if(GetForegroundWindow()!=main&&!IsJgb(GetForegroundWindow())){SetForegroundWindow(main);Thread.Sleep(200);}Focus();
   bounds=Rectangle.Intersect(Frame(main),new Rectangle(0,0,GetSystemMetrics(0),GetSystemMetrics(1)));
   if(bounds.Width<850||bounds.Height<600)throw new Exception("Maximize GCCP on primary display");
   ocr=OcrEngine.TryCreateFromLanguage(new Language("zh-Hans-CN"));if(ocr==null)throw new Exception("Windows Chinese OCR is unavailable");
   var top=new Rectangle(bounds.X,bounds.Y+100,bounds.Width,Math.Min(90,bounds.Height/5));
   var bottom=new Rectangle(bounds.X+bounds.Width/4,bounds.Y+bounds.Height/2,bounds.Width*3/4,bounds.Height/2);
   var bar=new Rectangle(bottom.X,bottom.Y,bottom.Width,Math.Min(bottom.Height,170));
   step="打开人材机汇总";
   if(!Find(bar,"广材信[息皂]服[务夂]").HasValue){
      Click(Need(top,"人[材才][机杌][汇江][总芑]"),IntPtr.Zero,false);
   }
   var panel=Need(bar,"广材信[息皂]服[务夂]");done.Add(step);
   step="打开广材信息服务";
   var prob=new Rectangle(panel.X-95,panel.Y+18,600,100);
   if(!Find(prob,"更新[时吋][间问闫]").HasValue) Click(panel,IntPtr.Zero,false);
   var update=Need(prob,"更新[时吋][间问闫]");
   done.Add(step);
   step="选择"+label;
   var profession=new Rectangle(panel.X-113,update.Y-16,115,38);
   var pickPattern=kind=="construction"?"房[建逮]":label;
   if(!Find(profession,pickPattern).HasValue){
     Point arrow=new Point(profession.Left+105,update.Y);
     if(Popup(arrow)==IntPtr.Zero) Click(arrow,IntPtr.Zero,false);
     step="定位广材专业弹层"; var po=NeedPopup(arrow); var pr=Frame(po);
     var hit=Find(pr,pickPattern);
     if(!hit.HasValue && kind=="association")hit=Find(new Rectangle(pr.X,pr.Bottom-29,pr.Width,29),pickPattern);
     if(!hit.HasValue && kind=="highway")hit=Find(new Rectangle(pr.X,pr.Y+24,pr.Width,29),pickPattern);
     if(!hit.HasValue && kind=="construction")hit=Find(new Rectangle(pr.X,pr.Y,pr.Width,34),pickPattern);
     if(!hit.HasValue){
       if(kind!="association" || pr.Width<100 || pr.Width>190 || pr.Height<105 || pr.Height>155 || !Find(pr,"房建").HasValue || !Find(pr,"公路").HasValue || !Find(pr,"国家电网").HasValue)throw new Exception("Unrecognized Guangcai professional menu");
       hit=new Point(pr.X+31,pr.Bottom-13);
     }
     Click(hit.Value,po,true);
     step="读回"+label+"专业";Need(profession,pickPattern);
   }
   done.Add("选择"+label);
   step="打开期数";
   var periodBox=new Rectangle(panel.X+28,update.Y-16,140,38);
   var date=Need(periodBox,@"20\d\d年");
   var periodArrow=new Point(update.X-48,date.Y);
   if(Popup(periodArrow)==IntPtr.Zero) Click(periodArrow,IntPtr.Zero,false);var pop=NeedPopup(periodArrow);done.Add(step);
   step="核对年份与期数";
   var popbox=Frame(pop);
   Need(new Rectangle(popbox.X,popbox.Y,popbox.Width,Math.Min(28,popbox.Height)),year);

   var monthPattern=month.Replace("0","[0O〇o]")+@"[月冃]";
   var which=Need(popbox,monthPattern+(kind=="association"?"京标价协":kind=="highway"?"公路":""));
   Click(which,pop,true);
   Need(periodBox,year+@"年"+month.Replace("0","[0O〇o]")+@"[月冃]");
   done.Add(step);
   step="核对下载页或等待广材自动落盘";
   var downloadArea=new Rectangle(bounds.X+bounds.Width*3/4,update.Y+28,bounds.Width/4,bounds.Bottom-update.Y-28);
   var issueArea=new Rectangle(bounds.X+bounds.Width/2,update.Y+28,bounds.Width/2,bounds.Bottom-update.Y-28);
   var issuePattern="北京"+year+@"年"+month.Replace("0","[0O〇o]")+@"[月冃]"+(kind=="association"?"京标价协":kind=="highway"?"公路":"");
   var action=Until<object>(()=>{
     if(Ready(dir,kind))return true;
     var issue=Find(issueArea,issuePattern);
     if(!issue.HasValue)return null;
     var target=Find(downloadArea,@"[一—]键下载");
     return target.HasValue?(object)target.Value:null;
   },12);
   if(action is Point){
     step="一键下载";Click((Point)action,IntPtr.Zero,false);done.Add(step);
     step="校验原厂包落盘";
     Until<object>(()=>Ready(dir,kind)?(object)true:null,35);
   }else done.Add("广材已自动落盘");
   Console.WriteLine(json.Serialize(new {status="downloaded",period=args[0],package=dir,steps=done}));
  } catch(Exception e) {Console.WriteLine(json.Serialize(new{status="blocked",step=step,reason=e.GetBaseException().Message,steps=done}));Environment.ExitCode=2;}
 }
}
