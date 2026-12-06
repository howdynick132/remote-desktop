// No Win32 calls: validates display-maintenance decisions without changing screens.
using System;
public class DisplayModePolicyTests {
    static Snapshot Mode(int width,int height) {
        var s=new Snapshot();
        s.displays.Add(new DisplayState {id="test-screen",width=width,height=height,
            refreshNumerator=200000,refreshDenominator=1000,rotation=1,scaling=1,primary=true});
        return s;
    }
    static void Check(bool value,string message) {if(!value)throw new Exception(message);}
    public static int Main() {
        try {
            var expected=Mode(1920,1080);
            // Fortnite's actual Nov 10 startup: 2560x1380 window on a 1080p
            // desktop. Taskbar/title-bar height must not hide an oversized game.
            Check(DisplayBridge.WindowRequestsGameMode(2560,1380,1920,1080,2560,1440,true,false,false),"Fortnite 2560x1380 borderless startup ignored");
            Check(DisplayBridge.WindowRequestsGameMode(2560,1380,1920,1080,2560,1440,true,true,true),"Captioned Unreal game startup ignored");
            Check(DisplayBridge.WindowRequestsGameMode(2500,1440,1920,1080,2560,1440,true,false,false),"Height-led oversized game ignored");
            Check(!DisplayBridge.WindowRequestsGameMode(1920,1080,1920,1080,2560,1440,true,false,true),"Ordinary 1080p fullscreen game enlarged");
            Check(!DisplayBridge.WindowRequestsGameMode(2560,1380,1920,1080,2560,1440,true,true,false),"Oversized normal captioned application enlarged");
            Check(!DisplayBridge.WindowRequestsGameMode(2560,1380,1920,1080,2560,1440,false,false,true),"Offscreen/non-covering window enlarged");
            Check(!DisplayBridge.WindowRequestsGameMode(2560,720,1920,1080,2560,1440,true,false,true),"Wide short window enlarged");
            Check(!DisplayBridge.WindowRequestsGameMode(1280,1440,1920,1080,2560,1440,true,false,true),"Tall narrow window enlarged");
            Check(!DisplayBridge.WindowRequestsGameMode(2560,1440,2560,1440,2560,1440,true,false,true),"Native-sized window requested redundant promotion");
            Check(!DisplayBridge.WindowRequestsGameMode(2560,1380,1920,1080,0,0,true,false,true),"Disabled game profile requested");
            Check(DisplayBridge.IsGameWindowClass("UnrealWindow"),"Unreal window class not recognized");
            Check(DisplayBridge.IsGameWindowClass("UnityWndClass"),"Unity window class not recognized");
            Check(!DisplayBridge.IsGameWindowClass("Chrome_WidgetWin_1"),"Ordinary browser identified as a game");
            Check(!DisplayBridge.GameProfileRequested(true,false,Mode(1920,1080),2560,1440),"1080p fullscreen app forced to 1440p");
            Check(DisplayBridge.GameProfileRequested(true,false,Mode(2560,1440),2560,1440),"Game requested 1440p ignored");
            Check(DisplayBridge.GameProfileRequested(false,true,Mode(1920,1080),2560,1440),"Oversized game window ignored");
            var scanout=Mode(1920,1080).displays[0];scanout.targetWidth=2560;scanout.targetHeight=1440;
            Check(!DisplayBridge.FillsOutput(scanout),"Identity scaling on a larger target accepted");
            scanout.scaling=2;Check(!DisplayBridge.FillsOutput(scanout),"Centered/unscaled output accepted");
            scanout.scaling=4;Check(DisplayBridge.FillsOutput(scanout),"Aspect-preserving GPU scaling rejected");
            scanout.scaling=1;scanout.gpuScaling=6;Check(DisplayBridge.FillsOutput(scanout),"Verified NVIDIA aspect scaling rejected");
            scanout.gpuScaling=3;Check(!DisplayBridge.FillsOutput(scanout),"NVIDIA no-scaling/centered mode accepted");scanout.gpuScaling=0;
            scanout.scaling=3;Check(DisplayBridge.FillsOutput(scanout),"Full-output scaling rejected");
            scanout.scaling=1;scanout.targetWidth=1920;scanout.targetHeight=1080;
            Check(DisplayBridge.FillsOutput(scanout),"Matching source/target rejected");
            int corrections=0;
            Action<Snapshot> restore=s=>{Check(Object.ReferenceEquals(s,expected),"Wrong restoration baseline");corrections++;};
            Check(!DisplayBridge.MaintainMode(expected,()=>Mode(1920,1080),restore,()=>true),"Stable mode changed");
            foreach(var changed in new[]{Mode(2560,1440),Mode(1280,720),Mode(2560,1440)})
                Check(DisplayBridge.MaintainMode(expected,()=>changed,restore,()=>true),"Game transition not corrected");
            Check(corrections==3,"Game enter/exit/relaunch corrections missing");
            var topology=Mode(1920,1080);topology.displays.Add(new DisplayState{id="secondary"});
            Check(DisplayBridge.MaintainMode(expected,()=>topology,restore,()=>true),"Second monitor not corrected");
            var rate=Mode(1920,1080);rate.displays[0].refreshNumerator=60000;
            Check(DisplayBridge.MaintainMode(expected,()=>rate,restore,()=>true),"Refresh drift not corrected");
            var scale=Mode(1920,1080);scale.displays[0].scaling=3;
            Check(DisplayBridge.MaintainMode(expected,()=>scale,restore,()=>true),"Output scaling not corrected");
            var rotated=Mode(1920,1080);rotated.displays[0].rotation=2;
            Check(DisplayBridge.MaintainMode(expected,()=>rotated,restore,()=>true),"Rotation drift not corrected");
            int before=corrections;
            Check(!DisplayBridge.MaintainMode(expected,()=>{throw new Exception("Inactive capture");},restore,()=>false),"Inactive lease maintained");
            int checks=0;
            Check(!DisplayBridge.MaintainMode(expected,()=>Mode(2560,1440),restore,()=>++checks==1),"Released lease reapplied remote mode");
            Check(corrections==before,"Restoration raced lease release");
            bool failed=false;
            try {DisplayBridge.MaintainMode(expected,()=>{throw new Exception("Driver transition");},restore,()=>true);}
            catch {failed=true;}
            Check(failed && corrections==before,"Failed query used an unverified mode");
            failed=false;
            try {DisplayBridge.MaintainMode(expected,()=>Mode(2560,1440),s=>{throw new Exception("Driver busy");},()=>true);}
            catch {failed=true;}
            Check(failed,"Failed apply was hidden from guard retry policy");
            Check(expected.displays[0].width==1920 && expected.displays[0].height==1080,"Remote baseline mutated");
            var selection=new FullscreenModeSelection();
            Check(!selection.Observe(false,1),"Desktop started in game mode");
            Check(!selection.Observe(true,20),"One-frame fullscreen flash changed modes");
            Check(selection.Observe(true,20),"Fullscreen game did not select 1440p");
            Check(selection.Observe(false,20),"Game menu/window resize reset game mode");
            Check(selection.Observe(false,20),"Same game window lost its mode");
            Check(selection.Observe(null,0),"Unknown foreground reset the screen");
            Check(selection.Observe(false,1,true),"Task View/Alt-Tab changed a live game's mode");
            Check(selection.Observe(false,2,true),"Another app changed a background game's mode");
            Check(selection.Observe(null,0,true),"Transient unknown focus changed a live game's mode");
            Check(selection.Observe(false,1),"Brief focus transition changed mode immediately");
            Check(!selection.Observe(false,1),"Returning to desktop did not select 1080p");
            Check(!selection.Observe(true,20),"Relaunch skipped debounce");
            Check(selection.Observe(true,20),"Relaunch did not reselect 1440p");
            Check(DisplayBridge.IsFullscreenArea(0,0,2560,1440,0,0,1920,1080,false),"1440p game on smaller desktop not recognized");
            Check(!DisplayBridge.IsFullscreenArea(0,30,1920,1040,0,0,1920,1080,false),"Maximized normal window misclassified");
            Check(!DisplayBridge.IsFullscreenArea(0,0,1920,1080,0,0,1920,1080,true),"Windows desktop misclassified as game");
            Console.WriteLine("PASS native display-mode policy: stable no-op, game launch/exit/relaunch, topology, refresh, scaling, rotation, lease release race and driver failures");
            return 0;
        } catch(Exception e) {Console.Error.WriteLine(e.Message);return 1;}
    }
}
