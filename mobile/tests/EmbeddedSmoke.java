package cn.elaina.client;

import android.app.Application;
import android.app.Instrumentation;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ActivityInfo;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.os.Binder;
import android.os.SystemClock;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebView;
import android.widget.FrameLayout;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;

/** Exercise the real activity and both renderers, normally offscreen. */
final class EmbeddedSmoke {
    private final Instrumentation runner;
    private MainActivity activity;
    private FrameLayout root;
    private WebView shell, panel;
    private int checks, width = 360, height = 390;

    EmbeddedSmoke(Instrumentation runner) { this.runner = runner; }

    private <T> T ui(Callable<T> action) throws Exception {
        FutureTask<T> task = new FutureTask<>(action);
        runner.runOnMainSync(task);
        return task.get();
    }

    private void create() throws Exception {
        Context ctx = runner.getTargetContext();
        Intent intent = new Intent(ctx,MainActivity.class);
        ActivityInfo info = ctx.getPackageManager().getActivityInfo(intent.getComponent(),0);
        // newActivity attaches a context and Window but never starts a task or adds a display surface.
        activity = (MainActivity)runner.newActivity(MainActivity.class,ctx,new Binder(),
                (Application)ctx.getApplicationContext(),intent,info,"Embedded",null,null,null);
        activity.setTheme(info.theme);
        runner.callActivityOnCreate(activity,null);
        bind(activity);
        layout();
    }

    void bind(MainActivity target) {
        activity = target;
        ViewGroup content = activity.findViewById(android.R.id.content);
        root = (FrameLayout)content.getChildAt(0);
        shell = (WebView)root.getChildAt(0);
        shell.getSettings().setBlockNetworkImage(true);
    }

    private void layout() {
        if (root.isAttachedToWindow()) return;
        float density = root.getResources().getDisplayMetrics().density;
        int w = Math.round(width*density), h = Math.round(height*density);
        root.measure(View.MeasureSpec.makeMeasureSpec(w,View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(h,View.MeasureSpec.EXACTLY));
        root.layout(0,0,w,h);
    }

    private String eval(WebView target, String js) throws Exception {
        CompletableFuture<String> result = new CompletableFuture<>();
        ui(() -> { layout(); target.evaluateJavascript(js,result::complete); return null; });
        return result.get(5,TimeUnit.SECONDS);
    }

    private void until(String label, Callable<Boolean> condition) throws Exception {
        long end = SystemClock.elapsedRealtime()+12000;
        do {
            if (condition.call()) { checks++; return; }
            Thread.sleep(70);
        } while (SystemClock.elapsedRealtime()<end);
        throw new AssertionError(label+" "+eval(shell,"[location.pathname,document.body.innerText.slice(0,200),"
                +"document.querySelector('#feed')?.scrollTop,document.querySelector('.shortcuts')?.offsetHeight,"
                +"document.querySelectorAll('#feed .contact-main').length,document.querySelector('#feed .contact-main')?.dataset.key]"));
    }

    private void expect(WebView target,String label,String condition) throws Exception {
        until(label, () -> "true".equals(eval(target,"Boolean("+condition+")")));
    }

    private void click(WebView target,String selector) throws Exception {
        String el = "document.querySelector("+JSONObject.quote(selector)+")";
        expect(target,selector,el+" && !"+el+".disabled");
        eval(target,el+".click()");
    }

    private void mount(String route) throws Exception {
        click(shell,"#feed [data-route='"+route+"']");
        expect(shell,"Embedded page","document.querySelector('#shell.embedded #embedded-panel > .panel-slot')");
        expect(shell,"Panel subtitle only identifies the robot","document.querySelector('.panel-bar small')?.textContent===App.bot.name");
        until("Native WebView in the same activity",() -> ui(() -> {
            layout();
            if (root.getChildCount()!=2 || root.getChildAt(0)!=shell) return false;
            ViewGroup slot = (ViewGroup)root.getChildAt(1);
            for (int i=0;i<slot.getChildCount();i++) if (slot.getChildAt(i) instanceof WebView) {
                panel = (WebView)slot.getChildAt(i);
                return panel.getWidth()>0 && panel.getHeight()>0;
            }
            return false;
        }));
    }
    private static final String MODE = "document.querySelector('[data-ec-mode-switch]')?.shadowRoot?.querySelector('button')";
    private void checkMode(boolean adapted) throws Exception {
        expect(panel,"Layout switch in the visible bottom right, adapted="+adapted,
                "(()=>{const b="+MODE+",r=b?.getBoundingClientRect();"
                +"return b?.textContent==='"+(adapted?"原版":"适配版")+"' && "
                +"document.documentElement.hasAttribute('data-ec-mobile')==="+adapted+" && "
                +"document.getElementById('ec-adapted-style').media==='"+(adapted?"all":"not all")+"' && "
                +"r.height>=40 && r.right<=innerWidth && r.bottom<=innerHeight && "
                +"r.right>document.documentElement.clientWidth-30 && r.bottom>innerHeight-30 && "
                +"document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)===b.getRootNode().host})()");
    }
    private void switchMode(boolean adapted) throws Exception {
        eval(panel,MODE+".click()");
        checkMode(adapted);
    }
    private void dragSwitch() throws Exception {
        expect(panel,"Move the floating button away and back without toggling", "(()=>{"
                +"const b="+MODE+",y=()=>b.getBoundingClientRect().top,start=y();"
                +"const drag=dy=>{const p=y()+22,send=(type,cy)=>b.dispatchEvent(new TouchEvent(type,{cancelable:true,"
                +"touches:type==='touchend'?[]:[new Touch({identifier:1,target:b,clientY:cy})]}));"
                +"send('touchstart',p);send('touchmove',p+dy);return !send('touchend')};"
                +"return drag(-85) && Math.abs(y()-start+85)<2 && drag(85) && Math.abs(y()-start)<2 && "
                +"!document.documentElement.hasAttribute('data-ec-mobile')})()");
    }
    private void open(String route,String marker) throws Exception {
        mount("custom/"+route);
        expect(panel,"Original extension with no app bridge","typeof Elaina==='undefined' && "
                +"document.querySelector('#fixture')?.textContent==='"+marker+"-SITE-1'"
                +" && document.body.dataset.platform==='Linux'");
        checkLayout();
        checkMode(false);
    }
    // Optional integration with the sibling plugin's original HTML and loopback-only test responses.
    private void starRail(boolean screenshots) throws Exception {
        height = 860;
        mount("custom/starrail");
        checkLayout();
        checkMode(false);
        expect(panel,"Star Rail status received","document.querySelector('#status')?.matches('.ok,.bad')");
        String status = eval(panel,"[location.pathname,document.querySelector('#status').title,"
                +"document.querySelector('#planList').innerText,performance.getEntriesByType('resource')"
                +".filter(e=>e.name.includes('/ext/')).map(e=>new URL(e.name).pathname)]");
        if ("true".equals(eval(panel,"!!document.querySelector('#status.bad')")))
            throw new AssertionError("Star Rail API failed "+status);
        expect(panel,"Star Rail settings, activity log, and tasks "+status,
                "!document.querySelector('#openSettings').disabled && document.querySelector('#planCount').textContent==='3 项' && "
                +"document.querySelector('#status').textContent==='配置任务已完成' && document.querySelector('#names').value==='Default' && "
                +"document.querySelector('#records').textContent==='本地测试记录' && !document.body.innerText.includes('after JSON')");
        // An offscreen WebView can report hidden. The plugin pauses its own captures when hidden.
        eval(panel,"if(document.hidden)Object.defineProperty(document,'hidden',{value:false,configurable:true})");
        click(panel,"#snap");
        String ready = "document.querySelector('#game').naturalWidth===800 && document.querySelector('#game').naturalHeight===450"
                +" && !document.querySelector('#game').hidden";
        expect(panel,"Star Rail image received",ready);
        if (screenshots) capture("starrail");
        click(panel,"#openSettings");
        expect(panel,"Star Rail preferences","document.querySelector('#preferences[open] #target')?.value==='信用点'");
        click(panel,"#preferences [data-close]");
        switchMode(true);
        eval(panel,"window.firstImage=document.querySelector('#game').src");
        click(panel,"#reload");
        expect(panel,"Star Rail refreshed in adapted layout",ready+" && document.querySelector('#game').src!==firstImage"
                +" && document.querySelector('#planList .plan-row') && document.querySelector('#status.ok')");
        if (screenshots) capture("starrail-adapted");
        switchMode(false);
        click(shell,".panel-bar [data-panel=refresh]");
        expect(panel,"Reloaded Star Rail in its original layout",
                "typeof window.firstImage==='undefined' && location.pathname==='/api/web-pages/starrail' && "
                +"document.querySelector('#status.ok') && document.querySelector('#planCount')?.textContent==='3 项'");
        checkMode(false);
        click(shell,".panel-bar [data-panel=back]");
        returned("document.querySelector('#feed [data-kind=plugin].selected')");
    }

    // Exercise Android's own hit testing within this offscreen subtree only.
    private boolean hits(float x,float y,WebView expected) {
        View[] target = {null};
        View.OnTouchListener listen = (v,e) -> {target[0]=v;return true;};
        shell.setOnTouchListener(listen);
        panel.setOnTouchListener(listen);
        long now = SystemClock.uptimeMillis();
        MotionEvent touch = MotionEvent.obtain(now,now,MotionEvent.ACTION_DOWN,x,y,0);
        try {
            root.dispatchTouchEvent(touch);
            touch.setAction(MotionEvent.ACTION_CANCEL);
            root.dispatchTouchEvent(touch);
            return target[0]==expected;
        } finally {
            touch.recycle();
            shell.setOnTouchListener(null);
            panel.setOnTouchListener(null);
        }
    }

    private void checkLayout() throws Exception {
        until("Embedded bounds and touch targets at 360x"+height,() -> {
            JSONArray a = new JSONArray(eval(shell,"(()=>{const rect=s=>document.querySelector(s).getBoundingClientRect(),"
                    +"p=rect('.panel-slot'),nav=rect('.nav button'),bar=rect('.panel-bar [data-panel=back]');"
                    +"return [document.documentElement.clientWidth,document.documentElement.clientHeight,"
                    +"p.left,p.top,p.right,p.bottom,nav.x+nav.width/2,nav.y+nav.height/2,bar.x+bar.width/2,bar.y+bar.height/2]})()"));
            if (Math.abs(a.getDouble(1)-height)>2 || a.getDouble(0)<=0) return false;
            return ui(() -> {
                View slot = root.getChildAt(1);
                float scale = root.getWidth()/(float)a.getDouble(0);
                int[] bounds = {slot.getLeft(),slot.getTop(),slot.getRight(),slot.getBottom()};
                for (int i=0;i<4;i++) if (Math.abs(bounds[i]-a.getDouble(i+2)*scale)>3) return false;
                return hits(root.getWidth()/2f,(slot.getTop()+slot.getBottom())/2f,panel)
                        && hits((float)a.getDouble(6)*scale,(float)a.getDouble(7)*scale,shell)
                        && hits((float)a.getDouble(8)*scale,(float)a.getDouble(9)*scale,shell);
            });
        });
    }

    private void returned(String condition) throws Exception {
        expect(shell,"Restored app shell","!document.querySelector('#shell.embedded') && "+condition);
        until("Panel detached",() -> ui(() -> root.getChildCount()==1 && root.getChildAt(0)==shell));
    }
    private void capture(String name) throws Exception {
        // Only the synthetic test activity is drawn. Never take a screenshot of the device.
        Thread.sleep(280);
        ui(() -> {
            layout();
            Bitmap frame = Bitmap.createBitmap(root.getWidth(),root.getHeight(),Bitmap.Config.ARGB_8888);
            try (FileOutputStream out = new FileOutputStream(new File(activity.getExternalFilesDir(null),name+".png"))) {
                root.draw(new Canvas(frame));
                frame.compress(Bitmap.CompressFormat.PNG,100,out);
            } finally { frame.recycle(); }
            return null;
        });
    }
    // Hold just the chosen write inside the test WebView. No real install or save is sent.
    private void holdWrite(String endpoint) throws Exception {
        eval(panel,"(()=>{const original=window.fetch;window.writeCount=0;window.fetch=(url,options)=>{"
                +"if(!url.endsWith("+JSONObject.quote(endpoint)+"))return original(url,options);"
                +"window.writeCount++;return new Promise(resolve=>{window.endWrite=success=>{"
                +"window.endWrite=null;resolve(new Response(JSON.stringify({success,message:success?'测试完成':'测试失败'})))}})}})()");
    }
    private void startUpdate() throws Exception {
        click(panel,"[data-tab='4']");
        click(panel,".mk-item");
        expect(panel,"Update offered","document.querySelector('[data-install]')?.textContent==='更新'");
        click(panel,"[data-install]");
        click(panel,".shade [data-ok]");
        expect(panel,"Update waiting","typeof window.endWrite==='function' && document.querySelector('[data-install]').disabled");
    }
    private void marketExit(boolean screenshots) throws Exception {
        mount("market");
        expect(panel,"Market ready","document.querySelector('.mk-item')");
        holdWrite("/api/market/install");
        startUpdate();
        runner.runOnMainSync(activity::onBackPressed);
        expect(panel,"Back during update returns immediately to list","!document.querySelector('.mk-detail') && document.querySelector('.mk-root').offsetHeight");
        expect(panel,"List shows pending update","document.querySelector('.mk-item .mk-action')?.textContent==='更新中…'");
        if (screenshots) capture("market-updating");
        eval(panel,"document.querySelector('.mk-item').click()");
        expect(panel,"No duplicate update","writeCount===1 && !document.querySelector('.mk-detail') && !document.querySelector('.shade')");
        click(panel,"[data-tab='2']");
        click(panel,".mk-item");
        expect(panel,"Unrelated detail","document.querySelector('.mk-name')?.textContent.includes('image_hosting')");
        eval(panel,"endWrite(true)");
        expect(panel,"Update completed","document.querySelector('#notice').textContent.includes('测试完成')");
        click(panel,"[data-read]");
        expect(panel,"Late update did not pop the detail","document.querySelector('.mk-doc')");
        click(shell,".panel-bar [data-panel=back]");
        expect(panel,"Reader closed","!document.querySelector('.mk-doc')");
        click(panel,".page:last-child header button");
        startUpdate();
        click(shell,".panel-bar [data-panel=back]");
        expect(panel,"Toolbar back works during update","!document.querySelector('.mk-detail')");
        eval(panel,"endWrite(false)");
        expect(panel,"Failure unlocks retry","document.querySelector('.mk-action')?.textContent==='可更新' && document.querySelector('#notice').textContent.includes('测试失败')");
        startUpdate();
        click(shell,".nav [data-idx='3']");
        returned("document.querySelector('#feed [data-kind=module].selected')");
    }

    private void editInPlace(boolean screenshots) throws Exception {
        mount("plugins");
        expect(panel,"Mobile manager","document.querySelector('.pm-root .pm-item')");
        expect(panel,"Manager has no extension layout switch","!document.querySelector('[data-ec-mode-switch]')");
        checkLayout();
        if (screenshots) capture("manager");
        click(panel,"[data-pm=filter][data-id=module]");
        click(panel,".pm-item[data-id='m/image_hosting']");
        click(panel,".pm-detail [data-pm=edit]");
        click(panel,".pm-editor input[type=checkbox]");
        click(shell,".nav [data-idx='2']");
        expect(panel,"Confirm edits before leaving tab","document.querySelector('[role=dialog]')?.textContent.includes('尚未保存')");
        click(panel,".shade button:first-child");
        expect(shell,"Cancel keeps original tab","document.querySelector('#embedded-panel') && document.querySelector('.nav .current[data-idx=\"3\"]')");
        click(shell,".panel-bar [data-panel=back]");
        click(panel,".shade [data-ok]");
        expect(panel,"Back only one level","!document.querySelector('.pm-editor') && document.querySelector('.pm-detail')");
        holdWrite("/api/config-file/save");
        click(panel,".pm-detail [data-pm=edit]");
        click(panel,".pm-editor input[type=checkbox]");
        click(panel,".pm-editor [data-pm=save]");
        click(panel,".shade [data-ok]");
        expect(panel,"Save waiting","typeof window.endWrite==='function'");
        click(shell,".nav [data-idx='2']");
        expect(panel,"Offer to leave during save","document.querySelector('.shade [data-ok]')?.textContent==='离开'");
        click(panel,".shade button:first-child");
        expect(panel,"Keep waiting for editor save","document.querySelector('.pm-editor [data-pm=save]').disabled && !document.querySelector('.shade')");
        runner.runOnMainSync(activity::onBackPressed);
        click(panel,".shade [data-ok]");
        expect(panel,"Leave stalled save","!document.querySelector('.pm-editor') && document.querySelector('.pm-detail')");
        click(panel,".pm-detail [data-pm=edit]");
        click(panel,".pm-editor input[type=checkbox]");
        click(shell,".panel-bar [data-panel=back]");
        expect(panel,"New editor has its own prompt","document.querySelector('.shade [data-ok]')?.textContent==='放弃'");
        eval(panel,"endWrite(true)");
        expect(panel,"Late save preserves newer prompt","document.querySelector('.shade [data-ok]')?.textContent==='放弃' && document.querySelector('.pm-editor')");
        click(panel,".shade [data-ok]");
        expect(panel,"Second editor closed","!document.querySelector('.pm-editor')");
        click(shell,".panel-bar [data-panel=back]");
        expect(panel,"Manager list restored","!document.querySelector('.pm-detail')");
        click(shell,".panel-bar [data-panel=back]");
        returned("document.querySelector('.nav .current[data-idx=\"3\"]') && document.querySelector('#feed [data-kind=module].selected')");
    }

    private void statistics(boolean screenshots) throws Exception {
        expect(shell,"No duplicate group assistant","document.querySelectorAll('#feed .dialog-row').length===11"
                +" && !document.querySelector('#feed').textContent.includes('群助手')");
        if (screenshots) capture("messages");
        click(shell,".nav [data-idx='1']");
        expect(shell,"Statistics subtitle has no site address","document.querySelector('.overview-header .cut')?.textContent==='星海Elaina'");
        expect(shell,"Statistics cards at 360dp","document.querySelectorAll('.trend-chart').length===7"
                +" && document.querySelectorAll('.sparkline').length===4"
                +" && [...document.querySelectorAll('.trends,.trend-legend button,.stat-highlight')].every(e=>e.scrollWidth<=e.clientWidth+1)");
        expect(shell,"Pending dates break curves and keep independent event counts",
                "(()=>{const trends=createTrends({esc:String,number:String}), node=document.createElement('div');"
                +"const chart={labels:['01-01','01-02','01-03','01-04','01-05'],pending:true,"
                +"msg_total:[0,5,null,6,2],msg_received:[null,null,null,null,null],ev_group_join:[1,2,0,1,0]};"
                +"node.innerHTML=trends.render({chart},5,'');"
                +"return node.querySelectorAll('[data-curve=msg_total] path[stroke]').length===2"
                +" && node.querySelector('[data-curve=ev_group_join]') && !node.querySelector('[data-line=msg_received]')"
                +" && !/NaN|Infinity/.test(node.innerHTML)})()");
        if (screenshots) capture("statistics");
        click(shell,"[data-chart=messages] [data-point='1']");
        expect(shell,"Linked date and separate hourly readout",
                "document.querySelectorAll('.daily-plots [data-point=\"1\"][aria-pressed=true]').length===5"
                +" && new Set([...document.querySelectorAll('.daily-plots .chart-date')].map(el=>el.textContent)).size===1"
                +" && document.querySelectorAll('.hour-plots [aria-pressed=true][data-point]').length===2");
        click(shell,"[data-period=month]");
        expect(shell,"All daily charts for 30 days","document.querySelectorAll('.daily-plots [data-point]').length===150");
        if (screenshots) {
            for (String key : new String[]{"messages","scenes","active","groups","friends"}) {
                eval(shell,"{const feed=document.querySelector('#feed'), card=feed.querySelector('[data-chart="+key+"]');"
                        +"feed.scrollTop+=card.getBoundingClientRect().top-feed.getBoundingClientRect().top"
                        +"-feed.querySelector('.trend-range').offsetHeight;}");
                capture("stats-"+key);
            }
        }
        click(shell,".trend-range [data-do=trend-jump]");
        expect(shell,"Hourly jump","Math.abs(document.querySelector('.hour-plots').getBoundingClientRect().top-"
                +"document.querySelector('#feed').getBoundingClientRect().top)<2");
        if (screenshots) {
            capture("stats-hourly");
            eval(shell,"document.querySelector('[data-chart=recent]').scrollIntoView({block:'start'})");
            capture("stats-recent");
        }
        click(shell,".hour-plots [data-do=trend-jump]");
        expect(shell,"Jump back to daily trends","Math.abs(document.querySelector('.daily-plots').getBoundingClientRect().top-"
                +"document.querySelector('#feed').getBoundingClientRect().top)<2");
    }

    private void hold(String selector) throws Exception {
        touch(selector,620);
    }
    private void touch(String selector,int duration) throws Exception {
        JSONArray rect = new JSONArray(eval(shell,"(()=>{const r=document.querySelector("+JSONObject.quote(selector)+").getBoundingClientRect();"
                +"return [(r.left+r.width/2)*devicePixelRatio,(r.top+r.height/2)*devicePixelRatio]})()"));
        long down = SystemClock.uptimeMillis();
        for (int action : new int[]{MotionEvent.ACTION_DOWN,MotionEvent.ACTION_UP}) {
            ui(() -> {
                MotionEvent event = MotionEvent.obtain(down,SystemClock.uptimeMillis(),action,
                        (float)rect.getDouble(0),(float)rect.getDouble(1),0);
                event.setSource(android.view.InputDevice.SOURCE_TOUCHSCREEN);
                try { root.dispatchTouchEvent(event); } finally { event.recycle(); }
                return null;
            });
            Thread.sleep(action==MotionEvent.ACTION_DOWN ? duration : 150);
        }
    }
    private void swipeDialog(String key) throws Exception {
        String selector = ".dialog-row[data-key='"+key+"']";
        // Pinning replaces the rows. Let the detached WebView update its native hit
        // targets before dispatching a new swipe, just as for the avatar gesture.
        expect(shell,"Dialog is ready for a swipe: "+key,
                "(()=>{const b=document.querySelector("+JSONObject.quote(selector)+"),r=b?.getBoundingClientRect();"
                +"return r && r.width>0 && b.contains(document.elementFromPoint(r.left+.8*r.width,r.top+r.height/2))})()");
        Thread.sleep(150);
        JSONArray rect = new JSONArray(eval(shell,"(()=>{const r=document.querySelector("+JSONObject.quote(selector)+").getBoundingClientRect();"
                +"return [r.width*devicePixelRatio,(r.top+r.height/2)*devicePixelRatio,r.left*devicePixelRatio]})()"));
        long down = SystemClock.uptimeMillis();
        for (int i=0;i<=9;i++) {
            int action = i==0 ? MotionEvent.ACTION_DOWN : i==9 ? MotionEvent.ACTION_UP : MotionEvent.ACTION_MOVE;
            float x = (float)(rect.getDouble(2)+rect.getDouble(0)*(.8-.06*Math.min(i,8)));
            ui(() -> {
                MotionEvent event = MotionEvent.obtain(down,SystemClock.uptimeMillis(),action,x,(float)rect.getDouble(1),0);
                event.setSource(android.view.InputDevice.SOURCE_TOUCHSCREEN);
                try { root.dispatchTouchEvent(event); } finally { event.recycle(); }
                return null;
            });
            Thread.sleep(24);
        }
        expect(shell,"Swipe reveals a tappable pin action without opening chat: "+key,
                "(()=>{const b=document.querySelector("+JSONObject.quote(selector)+").nextElementSibling,r=b.getBoundingClientRect();"
                +"return !document.querySelector('#pages .layer') && r.right<=document.documentElement.clientWidth+1"
                +" && r.width>=48 && b===document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)})()");
    }
    private void dragChat(float distance, int end, boolean screenshot) throws Exception {
        dragChatArea(".ec-scroll",distance,0,end,screenshot);
    }
    private void dragChatArea(String selector,float dx,float dy,int end,boolean screenshot) throws Exception {
        Thread.sleep(150);
        JSONArray point = new JSONArray(eval(shell,"(()=>{const r=document.querySelector("+JSONObject.quote(selector)+").getBoundingClientRect();"
                +"return [(r.left+r.width*.16)*devicePixelRatio,(r.top+r.height*.59)*devicePixelRatio,r.width*devicePixelRatio]})()"));
        long down = SystemClock.uptimeMillis();
        for (int i=0;i<=9;i++) {
            int action = i==0 ? MotionEvent.ACTION_DOWN : i==9 ? end : MotionEvent.ACTION_MOVE;
            double step = point.getDouble(2)*Math.min(i,8)/8;
            float x = (float)(point.getDouble(0)+dx*step), y = (float)(point.getDouble(1)+dy*step);
            ui(() -> {
                MotionEvent event = MotionEvent.obtain(down,SystemClock.uptimeMillis(),action,x,y,0);
                event.setSource(android.view.InputDevice.SOURCE_TOUCHSCREEN);
                try { root.dispatchTouchEvent(event); } finally { event.recycle(); }
                return null;
            });
            Thread.sleep(26);
            if (i==8 && dx!=0) {
                expect(shell,"Chat tracks the finger and exposes the real list",
                        "(()=>{const r=document.querySelector('.ec-chat').getBoundingClientRect(),"
                        +"h=document.querySelector('#home').getBoundingClientRect();"
                        +"return Math.abs(r.left/r.width-"+dx+")<.05 && h.left<0 && h.left>-.22*h.width"
                        +" && document.querySelector('.chat-shade') && !document.querySelector('.ec-action-menu')})()");
                if (screenshot) capture("chat-swipe");
                Thread.sleep(120);
            }
        }
    }

    private void pinchPhoto(boolean screenshots) throws Exception {
        // Network images are disabled in the shell test, including HTTPS app assets.
        try(java.io.InputStream in=activity.getAssets().open("elaina.png");
            java.io.ByteArrayOutputStream bytes=new java.io.ByteArrayOutputStream()){
            byte[] buf=new byte[8192];
            for(int n;(n=in.read(buf))!=-1;) bytes.write(buf,0,n);
            eval(shell,"previewPhoto('data:image/png;base64,"+
                    android.util.Base64.encodeToString(bytes.toByteArray(),android.util.Base64.NO_WRAP)+"',()=>{})");
        }
        expect(shell,"Viewer image decoded","document.querySelector('.ec-preview img')?.naturalWidth>0");
        long down=SystemClock.uptimeMillis();
        for (int step=0;step<=12;step++) {
            int i=step;
            ui(()->{
                int count=(i==0 || i==12)?1:2;
                int action=i==0?MotionEvent.ACTION_DOWN:i==1?MotionEvent.ACTION_POINTER_DOWN|256:
                        i==11?MotionEvent.ACTION_POINTER_UP|256:i==12?MotionEvent.ACTION_UP:MotionEvent.ACTION_MOVE;
                MotionEvent.PointerProperties[] props=new MotionEvent.PointerProperties[count];
                MotionEvent.PointerCoords[] coords=new MotionEvent.PointerCoords[count];
                for(int j=0;j<count;j++){
                    props[j]=new MotionEvent.PointerProperties();
                    props[j].id=j;
                    props[j].toolType=MotionEvent.TOOL_TYPE_FINGER;
                    coords[j]=new MotionEvent.PointerCoords();
                    coords[j].pressure=1;
                    coords[j].x=root.getWidth()*(.5f+(j==0?-1:1)*(.1f+.02f*Math.min(9,Math.max(0,i-1))));
                    coords[j].y=root.getHeight()*.5f;
                }
                MotionEvent event=MotionEvent.obtain(down,SystemClock.uptimeMillis(),action,count,props,coords,
                        0,0,1,1,0,0,android.view.InputDevice.SOURCE_TOUCHSCREEN,0);
                try { root.dispatchTouchEvent(event); } finally { event.recycle(); }
                return null;
            });
            Thread.sleep(25);
        }
        expect(shell,"Native pinch is retained after both fingers lift",
                "parseInt(document.querySelector('.ec-preview.zoomed output')?.textContent)>200 && !document.querySelector('.chat-shade')");
        if(screenshots) capture("photo-zoom");
        eval(shell,"App.back()");
    }

    private void dismissEmojiPanel() throws Exception {
        String open = "!document.querySelector('.ec-extra').hidden && document.querySelector('.ec-tools [aria-pressed=true]')";
        String closed = "document.querySelector('.ec-extra').hidden && !document.querySelector('.ec-tools [aria-pressed=true]')"
                +" && document.querySelector('.ec-draft').textContent==='😀' && !document.querySelector('.ec-sheet,.ec-action-layer')";
        click(shell,".ec-tools [data-act=emoji]");
        click(shell,".ec-extra [data-act=insert]");
        expect(shell,"Emoji inserted without closing the picker",open+" && document.querySelector('.ec-draft').textContent==='😀'");
        dragChatArea(".ec-extra",0,.13f,MotionEvent.ACTION_UP,false);
        expect(shell,"Scrolling inside the picker keeps it open",open);
        dragChatArea(".ec-scroll",0,-.16f,MotionEvent.ACTION_UP,false);
        expect(shell,"Upward message drag keeps the picker open",open);
        dragChat(.18f,MotionEvent.ACTION_UP,false);
        expect(shell,"Horizontal rebound keeps the picker open",open+" && !document.querySelector('.chat-shade')");
        dragChatArea(".ec-scroll",0,.22f,MotionEvent.ACTION_UP,false);
        expect(shell,"Downward message drag closes the picker and preserves the draft",closed);
        click(shell,".ec-tools [data-act=faces]");
        expect(shell,"Text faces open",open);
        dragChatArea(".ec-scroll",0,.22f,MotionEvent.ACTION_UP,false);
        expect(shell,"Downward drag also closes text faces",closed);
    }

    private void navigationMotion() throws Exception {
        // Seek to a known in-between frame even when this WebView is offscreen.
        String result = eval(shell,"(()=>{const $=s=>document.querySelector(s),home=$('#home'),"
                +"page=App.pushPage('<div class=scroll><div style=height:200vh></div></div>'),list=page.firstChild;"
                +"if(document.hidden || matchMedia('(prefers-reduced-motion: reduce)').matches || !page.animate){"
                +"const still=!page.getAnimations?.().length;App.back();return still && !$('.departing')?'ok':'unexpected animation'}"
                +"const seek=(el,t)=>{const a=el.getAnimations()[0];a.pause();a.currentTime=t};"
                +"seek(page,60);seek(home,60);list.scrollTop=110;"
                +"const x=el=>el.getBoundingClientRect().left,before=x(page),under=x(home);App.back();"
                +"const out=$('.departing');if(!out || page.isConnected || $('#pages .layer') || !out.hasAttribute('inert'))return 'stack';"
                +"seek(out,0);seek(home,0);"
                +"if(before<=0 || before>=innerWidth || under>=0 || Math.abs(x(out)-before)>1 || Math.abs(x(home)-under)>1)"
                +"return [before,under,x(out),x(home)];"
                +"if(list.scrollTop!==110)return 'lost scroll: '+list.scrollTop;"
                +"const sheet=App.pushPage('<div class=sheet>菜单</div>');sheet.classList.add('sheet-wrap');"
                +"if(out.isConnected || !sheet.firstChild.getAnimations().length)return 'interrupted';"
                +"seek(sheet,70);seek(sheet.firstChild,70);App.back();"
                +"return $('.departing .sheet') && !$('#pages .layer')?'ok':'sheet exit'})()");
        if (!"\"ok\"".equals(result)) throw new AssertionError("Interrupted page transition "+result);
        checks++;
        expect(shell,"Exit finishes without an extra tap",
                "!document.querySelector('.departing') && getComputedStyle(document.querySelector('#home')).transform==='none'");
        eval(shell,"{const nav=document.querySelectorAll('#home .nav button');nav[3].click();nav[0].click();"
                +"queueMicrotask(()=>{const pane=document.querySelector('#home .home-content');"
                +"const a=pane.getAnimations?.()[0];window.tabReversed=!ElainaMotion.enabled() || !!a && "
                +"a.effect.getKeyframes()[0].transform.includes('-')})}");
        expect(shell,"Rapid selection animates toward the last tab and settles",
                "window.tabReversed && document.querySelector('#home .nav .current').dataset.idx==='0'"
                +" && document.querySelector('#feed .dialog-row') && !document.querySelector('.departing')"
                +" && getComputedStyle(document.querySelector('#home .home-content')).transform==='none'");
    }

    private void swipeBackFromChat(boolean screenshots) throws Exception {
        eval(shell,"{const feed=document.querySelector('#feed');feed.scrollTop=48;window.beforeSwipe=feed.scrollTop}");
        click(shell,"#feed .dialog-row[data-key='group.G1000010']");
        expect(shell,"Swipe test chat is ready","document.querySelector('.ec-log .ec-bubble')");
        pinchPhoto(screenshots);
        dismissEmojiPanel();
        eval(shell,"document.querySelector('.ec-draft').textContent='草稿保留'");
        String restored = "!document.querySelector('.chat-shade,.ec-sheet,.ec-action-layer')"
                +" && document.querySelector('.ec-draft')?.textContent==='草稿保留'"
                +" && Math.abs(document.querySelector('.ec-chat').getBoundingClientRect().left)<1"
                +" && !document.querySelector('#home').style.transform";
        dragChat(.18f,MotionEvent.ACTION_UP,false);
        expect(shell,"Short swipe rebounds without opening a message",restored);
        dragChat(.54f,MotionEvent.ACTION_CANCEL,false);
        expect(shell,"Cancelled swipe keeps the conversation and draft",restored);
        dragChat(.56f,MotionEvent.ACTION_UP,screenshots);
        expect(shell,"Completed chat swipe returns to the same scroll position",
                "!document.querySelector('#pages .layer,.chat-shade,.chat-sliding,.departing') && !document.body.classList.contains('talking')"
                +" && document.querySelector('#home').getAttribute('aria-hidden')==='false' && !document.querySelector('#home').style.transform"
                +" && Math.abs(document.querySelector('#feed').scrollTop-beforeSwipe)<1");
        touch("#home .top-plus",50);
        expect(shell,"First native tap after swipe opens the menu","document.querySelector('.sheet') && !document.querySelector('.ec-chat')");
        eval(shell,"App.back()");
        eval(shell,"document.querySelector('#feed').scrollTop=0");
    }

    private void pinDialogs(boolean screenshots) throws Exception {
        String first = "document.querySelector('#feed .dialog-row').dataset.key";
        swipeDialog("group.G1000012");
        click(shell,".dialog-pin[data-key='group.G1000012']");
        expect(shell,"Pinned group precedes the latest chat",first+"==='group.G1000012' && document.querySelector('.is-pinned .dialog-pin-mark')");
        swipeDialog("group.G1000013");
        if (screenshots) capture("message-pin");
        LinkSmoke.swipeEdge(runner,root);
        expect(shell,"Back closes the swipe action","[...document.querySelectorAll('.dialog-swipe')].every(el=>el.scrollLeft===0)");
        hold(".dialog-row.is-pinned");
        expect(shell,"Hold offers unpin without entering chat","!document.querySelector('.ec-chat')"
                +" && document.querySelector('.sheet [data-option=\"2\"]')?.textContent==='取消置顶'");
        click(shell,".sheet [data-option='2']");
        expect(shell,"Unpin restores time order",first+"==='group.G1000010' && !document.querySelector('.is-pinned')");
    }
    private void holdAvatar() throws Exception {
        // This detached WebView can have a new DOM before the native touch surface has laid it out.
        expect(shell,"Avatar is exposed at the touch point",
                "(()=>{const a=document.querySelector('.top-face'),r=a.getBoundingClientRect();"
                +"return r.width>24 && a.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})()");
        Thread.sleep(150);
        hold(".top-face");
        expect(shell,"One site-local picker after releasing avatar",
                "document.querySelectorAll('#pages .layer').length===1 && !document.querySelector('#pages [data-site]') && "
                +"document.querySelectorAll('.bot-picker [data-do=choose]').length===2 && "
                +"document.querySelector('.bot-picker [aria-current=true]')?.dataset.appid===App.bot.appid");
        expect(shell,"Both rows fit and accept taps",
                "[...document.querySelectorAll('.bot-picker .setting')].every(b=>{const r=b.getBoundingClientRect();"
                +"return r.bottom<=document.querySelector('#shell').getBoundingClientRect().bottom && "
                +"b.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})");
    }
    private void pickerEdges(int w, int h) throws Exception {
        width=w;
        height=h;
        expect(shell,"Picker and backdrop cover the entire "+w+"x"+h+" content area",
                "(()=>{const {clientWidth:w,clientHeight:h}=document.documentElement,"
                +"layer=document.querySelector('.sheet-wrap'),picker=layer?.querySelector('.bot-picker');"
                +"if (!picker || Math.abs(w-"+w+")>1 || Math.abs(h-"+h+")>1) return false;"
                +"return [layer,picker].every(el=>{const r=el.getBoundingClientRect();"
                +"return Math.abs(r.left)<1 && Math.abs(r.right-w)<1 && Math.abs(r.bottom-h)<1})"
                +" && [1,w-2].every(x=>document.elementFromPoint(x,1)===layer"
                +" && picker.contains(document.elementFromPoint(x,h-2)))})()");
    }

    private void videoMessages(boolean screenshots) throws Exception {
        String chat="#feed .dialog-row[data-key='group.G1000016']";
        click(shell,chat);
        expect(shell,"Video cards keep the quote and captions without loading media",
                "document.querySelectorAll('.ec-log [data-act=play-video]').length===4 && !document.querySelector('video')"
                +" && document.querySelector('.ec-log blockquote').textContent==='星海　[视频]'"
                +" && document.querySelector('.ec-log').textContent.includes('之前拍的')"
                +" && document.querySelector('.ec-log').textContent.includes('刚刚拍的小视频')"
                +" && !document.querySelector('.ec-log').textContent.includes('/api/media/')");
        click(shell,".ec-log .ec-row:not(.ec-mine) [data-video*='/api/media/dddd']");
        eval(shell,"window.clip=document.querySelector('.ec-player video')");
        expect(shell,"Station MP4 plays with real decoded frames and controls",
                "clip?.controls && clip.videoWidth===160 && clip.currentTime>0 && !clip.paused");
        eval(shell,"ElainaVideo.pause();clip.currentTime=3");
        expect(shell,"Paused seek","clip.paused && !clip.seeking && Math.abs(clip.currentTime-3)<.1");
        runner.runOnMainSync(activity::onBackPressed);
        expect(shell,"Back releases the source and keeps the chat",
                "!document.querySelector('video') && !clip.hasAttribute('src') && document.querySelector('.ec-chat')");
        expect(shell,"Only the played video has a poster and duration",
                "document.querySelectorAll('.ec-log .ec-video canvas').length===1"
                +" && document.querySelector('.ec-video canvas~span').textContent==='0:06'");
        if (screenshots) capture("video-message");
        click(shell,".ec-log [data-video='']");
        expect(shell,"Resolve legacy video from original attachment","document.querySelector('.ec-player video')?.currentTime>0");
        click(shell,".ec-video-close");
        click(shell,".ec-log [data-video*='/api/media/eeee']");
        expect(shell,"Expired video can retry","document.querySelector('.ec-player [role=status] button')?.hidden===false");
        click(shell,".ec-player [role=status] button");
        expect(shell,"Retry finishes on failure","document.querySelector('.ec-player [role=status] button')?.hidden===false");
        click(shell,".ec-video-close");

        SiteClient client=new SiteClient(runner.getTargetContext());
        String site=new JSONObject(client.call("sites","{}")).getJSONObject("data").getString("active");
        String path="/api/media/dddddddddddddddddddddddddddddddd.mp4";
        android.webkit.WebResourceResponse part=client.video(site,path,"bytes=4-7");
        try (java.io.InputStream in=part.getData()) {
            if (part.getStatusCode()!=206 || !"4".equals(part.getResponseHeaders().get("Content-Length"))
                    || in.read()!='f' || in.read()!='t' || in.read()!='y' || in.read()!='p' || in.read()!=-1)
                throw new AssertionError("Incorrect MP4 byte range");
        }
        if (client.video(site,path,"bytes=1-2,3-4")!=null || client.video(site,"/api/auth/check",null)!=null)
            throw new AssertionError("Video route accepted an invalid request");
        File file=new File(activity.getCacheDir(),"sample.mp4");
        try (java.io.InputStream in=client.video(site,path,null).getData(); FileOutputStream out=new FileOutputStream(file)) {
            byte[] buf=new byte[4096];
            int n;
            while ((n=in.read(buf))!=-1) out.write(buf,0,n);
        }
        String selection=new JSONObject().put("name",file.getName()).put("mime","video/mp4")
                .put("token",MediaPicker.issue(android.net.Uri.fromFile(file))).toString();
        eval(shell,"window.originalPick=App.pickMedia;App.pickMedia=async kind=>kind==='gallery'?("+selection+"):null");
        click(shell,".ec-tools [data-act=image]");
        expect(shell,"Gallery recognizes video","document.querySelector('.ec-sheet h3')?.textContent==='发送视频'");
        click(shell,".ec-sheet .ec-primary");
        eval(shell,"App.pickMedia=originalPick");
        String last=".ec-log .ec-row:last-child .ec-video";
        expect(shell,"Local video preview","document.querySelector('.ec-log [data-delivery]')?.textContent==='已发送'"
                +" && document.querySelector('"+last+"')?.dataset.video.includes('/video/')");
        click(shell,last);
        expect(shell,"Play upload before history arrives","document.querySelector('.ec-player video')?.currentTime>0");
        click(shell,".ec-video-close");
        expect(shell,"Reconcile one video using its permanent station path",
                "!document.querySelector('.ec-log [data-delivery]') && document.querySelectorAll('.ec-log .ec-video').length===5"
                +" && document.querySelector('"+last+"')?.dataset.video.endsWith('"+path+"')");
        runner.runOnMainSync(activity::onBackPressed);
        expect(shell,"Video chat closed","!document.querySelector('.ec-chat')");
    }

    private void voiceMessages(boolean screenshots) throws Exception {
        click(shell,"#feed .dialog-row[data-key='group.G1000017']");
        expect(shell,"Four voice attachments, no media paths","document.querySelectorAll('.ec-log .ec-voice').length===4"
                +" && document.querySelector('.ec-log').textContent.includes('手机录音')"
                +" && !document.querySelector('.ec-log').textContent.includes('/api/media/')");
        String wav=".ec-voice[data-voice*='aaaa']", silk=".ec-voice[data-voice*='bbbb']";
        click(shell,wav);
        expect(shell,"Android plays original recording with SILK extension","document.querySelector(\""+wav+"\").dataset.state==='playing'");
        if (screenshots) capture("voice-playing");
        click(shell,silk);
        expect(shell,"Offline SILK decoding and playback","document.querySelector(\""+silk+"\").dataset.state==='playing'"
                +" && document.querySelector(\""+wav+"\").dataset.state==='idle'");
        click(shell,silk);
        expect(shell,"Tap to stop","!document.querySelector('.ec-voice[aria-pressed=true]')");
        click(shell,silk);
        expect(shell,"Replay encoded voice","document.querySelector(\""+silk+"\").dataset.state==='playing'");
        expect(shell,"Voice finishes by itself","document.querySelector(\""+silk+"\").dataset.state==='idle'");
        click(shell,".ec-voice[data-voice*='cccc']");
        expect(shell,"Expired attachment can retry","document.querySelector('.ec-voice[data-state=error]')");
        String legacy=".ec-mine .ec-voice[data-voice='']";
        click(shell,legacy);
        expect(shell,"Old outgoing label uses the original SILK when its WAV preview is unavailable",
                "document.querySelector('.ec-mine .ec-voice[data-state=playing]')?.closest('.ec-bubble').textContent.includes('以前发的语音')");
        expect(shell,"Keep the working URL for replay", "document.querySelector('.ec-mine .ec-voice[data-state=playing]').dataset.voice.includes('bbbb')");
        click(shell,wav);
        expect(shell,"Recording replays","document.querySelector(\""+wav+"\").dataset.state==='playing'");
        eval(shell,"window.previousVoice=document.querySelector(\""+wav+"\")");
        runner.runOnMainSync(activity::onBackPressed);
        expect(shell,"Back stops audio","!document.querySelector('.ec-chat') && previousVoice.dataset.state==='idle'");
        // Replace only the OS sound recorder with the silent fixture. The picker token,
        // multipart upload, local playback, history polling and reopened chat are real.
        SiteClient client=new SiteClient(runner.getTargetContext());
        String site=new JSONObject(client.call("sites","{}")).getJSONObject("data").getString("active");
        File sample=new File(activity.getCacheDir(),"recorder.wav");
        try (FileOutputStream out=new FileOutputStream(sample)) {
            out.write(client.voice(site,"/api/media/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.silk"));
        }
        String selection=new JSONObject().put("name","recorder.wav").put("mime","audio/wav")
                .put("token",MediaPicker.issue(android.net.Uri.fromFile(sample))).toString();
        String conversation="#feed .dialog-row[data-key='group.G1000017']";
        click(shell,conversation);
        expect(shell,"Recording chat ready","document.querySelectorAll('.ec-log .ec-voice').length===4");
        eval(shell,"window.realPicker=App.pickMedia;App.pickMedia=async kind=>kind==='record'?("+selection+"):null");
        click(shell,".ec-tools [data-act=audio]");
        click(shell,".ec-sheet [data-source=record]");
        click(shell,".ec-sheet .ec-primary");
        eval(shell,"App.pickMedia=realPicker");
        String last=".ec-log .ec-row:last-child .ec-voice";
        expect(shell,"Recording pending history","document.querySelector('.ec-log [data-delivery]')?.textContent==='已发送'"
                +" && document.querySelector('"+last+"')?.dataset.recording");
        click(shell,last);
        expect(shell,"Play recording immediately","document.querySelector('"+last+"').dataset.state==='playing'");
        expect(shell,"History reconciled one playable message","!document.querySelector('.ec-log [data-delivery]')"
                +" && document.querySelectorAll('.ec-log .ec-voice').length===5 && document.querySelector('"+last+"')?.dataset.voice.endsWith('.silk')");
        runner.runOnMainSync(activity::onBackPressed);
        expect(shell,"Close after sending","!document.querySelector('.ec-chat')");
        click(shell,conversation);
        expect(shell,"Reopened recording keeps both local and station sources","document.querySelector('"+last+"')?.dataset.recording"
                +" && document.querySelector('"+last+"')?.dataset.voice.endsWith('.silk')");
        eval(shell,"window.sentVoice=document.querySelector('"+last+"');window.stationVoice=sentVoice.dataset.voice;"
                +"sentVoice.dataset.voice=''");
        click(shell,".ec-log .ec-row:last-child .ec-bubble");
        expect(shell,"The whole recording bubble plays without a station URL","sentVoice.dataset.state==='playing' && !document.querySelector('.ec-sheet')");
        click(shell,last);
        eval(shell,"sentVoice.dataset.voice=stationVoice;sentVoice.dataset.recording='00000000-0000-0000-0000-000000000000'");
        click(shell,last);
        expect(shell,"An evicted recording falls back to the station","sentVoice.dataset.state==='playing'");
        runner.runOnMainSync(activity::onBackPressed);
        expect(shell,"Recording chat closed","!document.querySelector('.ec-chat')");
    }

    private void holdReceivedMessage(boolean screenshots) throws Exception {
        click(shell,".nav [data-idx='0']");
        click(shell,"#feed .dialog-row[data-key='group.G1000010']");
        // The login phase may already have sent an outgoing message after this one.
        expect(shell,"Recent received text available","document.querySelector('.ec-log')?.textContent.includes('你们用的哪个模拟器')");
        eval(shell,"[...document.querySelectorAll('.ec-log .ec-row:not(.ec-mine) .ec-bubble')]"
                +".find(el=>el.textContent.includes('你们用的哪个模拟器')).classList.add('hold-target')");
        String bubble = ".ec-log .hold-target";
        expect(shell,"Unobstructed incoming message","(()=>{const b=document.querySelector("+JSONObject.quote(bubble)+");"
                +"if(!b)return false;const r=b.getBoundingClientRect();"
                +"return b.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})()");
        hold(bubble);
        expect(shell,"Member actions stay open after release without a follow-up tap",
                "(()=>{const menu=document.querySelector('.ec-action-menu');return menu && !document.querySelector('.ec-sheet')"
                +" && menu.querySelector('[data-action=copy]') && menu.querySelector('[data-action=quote]')"
                +" && !menu.querySelector('[data-action=recall],[data-action=mute]')})()");
        if (screenshots) capture("message-member");
        runner.runOnMainSync(activity::onBackPressed);
        expect(shell,"Back closes only the message menu",
                "document.querySelector('.ec-chat') && !document.querySelector('.ec-action-menu,.ec-sheet')");
        runner.runOnMainSync(activity::onBackPressed);
        expect(shell,"Chat returns to the same robot's messages",
                "App.bot.appid==='100001' && !document.querySelector('#pages .layer')"
                +" && document.querySelector(\"#feed .dialog-row[data-key='group.G1000010']\")");
    }
    private void contactPages(boolean screenshots) throws Exception {
        // Only the second robot on this loopback site has over 50 entries in every filter.
        click(shell,".top-left");
        click(shell,"[data-do=choose][data-idx='1']");
        expect(shell,"Large directory robot","App.bot?.appid==='100003' && document.querySelector('#feed .dialog-row')");
        click(shell,".nav [data-idx='2']");
        String[] captures = {"contacts","remarks","groups","private"};
        String[] firstOnSecond = {"group.G10000353","group.G10000356","group.G10000352","user.U10000357"};
        int[] totals = {57,54,58,53};
        String previous = ".contact-pager button:first-of-type", next = ".contact-pager button:last-of-type";
        String page = "document.querySelector('.contact-pager .page-number')?.textContent";
        String count = "document.querySelectorAll('#feed .contact-main').length";
        for (int i=0;i<totals.length;i++) {
            if (i>0) click(shell,".tabline [data-idx='"+i+"']");
            expect(shell,captures[i]+" first page",page+"==='1 / 2' && "+count+"===50 && "
                    +"document.querySelector('.contact-pager .grow').textContent==='共 "+totals[i]+" 个会话' && "
                    +"document.querySelector('"+previous+"').disabled && "
                    +"!document.querySelector(\"#feed [data-key='"+firstOnSecond[i]+"']\")");
            if (screenshots) capture(captures[i]);
            eval(shell,"document.querySelector('#feed').scrollTop=1200");
            expect(shell,"Pagination remains accessible while scrolling",
                    "Math.abs(document.querySelector('.contact-controls').getBoundingClientRect().top-"
                    +"document.querySelector('#feed').getBoundingClientRect().top)<2");
            if (i==2) {
                String cornerState=eval(shell,"(()=>{const f=document.querySelector('#feed.contacts'),r=f.getBoundingClientRect();"
                        +"return [getComputedStyle(f).borderRadius,r.left,r.top,r.width,"
                        +"...[r.left+1,r.right-1].map(x=>document.elementFromPoint(x,r.top+1)?.className)]})()");
                expect(shell,"Scrolled group list clips both top corners, including the sticky tabs "+cornerState,
                        "(()=>{const f=document.querySelector('#feed.contacts'),r=f.getBoundingClientRect(),s=getComputedStyle(f);"
                        +"return f.scrollTop>1000 && [s.borderTopLeftRadius,s.borderTopRightRadius].every(v=>parseFloat(v)>=12)"
                        +" && [r.left+1,r.right-1].every(x=>!document.elementFromPoint(x,r.top+1)?.closest('.contact-pages'))})()");
                expect(shell,"Pinned filters and next page accept taps above the scrolled rows",
                        "(()=>{const f=document.querySelector('#feed'),c=f.querySelector('.contact-controls').getBoundingClientRect();"
                        +"return Math.abs(f.querySelector('.tabline').getBoundingClientRect().top-f.getBoundingClientRect().top)<2"
                        +" && [...f.querySelectorAll('.tabline button,.contact-pager button:enabled')].every(b=>{"
                        +"const r=b.getBoundingClientRect();return b.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})"
                        +" && [12,32,52].some(y=>document.elementFromPoint(c.left+c.width/2,c.bottom+y)?.closest('.contact-main'))})()");
                // Exercise a five-digit total without changing the directory fixture or its page state.
                expect(shell,"Long directory totals and page numbers fit without clipping",
                        "(()=>{const p=document.querySelector('.contact-pager'),probe=p.cloneNode(true);"
                        +"probe.querySelector('.grow').textContent='共 14774 个会话';probe.querySelector('.page-number').textContent='295 / 296';"
                        +"p.replaceWith(probe);try{return [probe,...probe.querySelectorAll('.grow,.page-number,button')]"
                        +".every(el=>el.scrollWidth<=el.clientWidth+1)}finally{probe.replaceWith(p)}})()");
                if (screenshots) capture("contacts-scrolled");
            }
            click(shell,next);
            expect(shell,captures[i]+" second page",page+"==='2 / 2' && "+count+"==="+(totals[i]-50)
                    +" && document.querySelector('#feed .contact-main')?.dataset.key==='"+firstOnSecond[i]+"'"
                    +" && document.querySelector('"+next+"').disabled"
                    +" && document.querySelector('#feed').scrollTop<=document.querySelector('.shortcuts').offsetHeight+1");
            if (i==0 && screenshots) capture("contacts-page2");
        }
        for (int i=0;i<totals.length;i++) {
            click(shell,".tabline [data-idx='"+i+"']");
            expect(shell,"Retained "+captures[i]+" page",page+"==='2 / 2' && "+count+"==="+(totals[i]-50));
            click(shell,previous);
            expect(shell,"Replaced "+captures[i]+" page",page+"==='1 / 2' && "+count+"===50");
        }
        click(shell,".top-left");
        click(shell,"[data-do=choose][data-idx='0']");
        expect(shell,"Restored original robot","App.bot?.appid==='100001' && document.querySelector('#feed .dialog-row')");
        click(shell,".nav [data-idx='2']");
        expect(shell,"No other robot's contacts or pagination",page+"==='1 / 1' && "+count+"===7 && "
                +"document.querySelectorAll('.contact-pager button:disabled').length===2");
        click(shell,".tabline [data-idx='3']");
        holdAvatar();
        click(shell,".bot-picker [data-appid='100003']");
        expect(shell,"Keep private conversations selected, refresh directory for chosen bot",
                "App.bot?.appid==='100003' && document.querySelector('.tabline .selected')?.dataset.idx==='3' && "
                +page+"==='1 / 2' && "+count+"===50 && !document.querySelector(\"[data-key^='user.U100001']\")");
        holdAvatar();
        click(shell,".bot-picker [data-appid='100001']");
        expect(shell,"Restore first robot without paging data from second bot",
                "App.bot?.appid==='100001' && "+page+"==='1 / 1' && "+count+"<50 && "+count+">0");
    }

    // Only this optional phase uses an actual task with Android's status bar.
    int runStatusBar(boolean screenshots, StringBuilder measurements) throws Exception {
        try {
            Intent intent = new Intent(runner.getTargetContext(), MainActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS);
            runner.startActivitySync(intent);
            until("Attached window with system insets", () -> ui(() ->
                    shell.isAttachedToWindow() && shell.getRootWindowInsets()!=null && shell.getWidth()>0));
            String group = "#feed .dialog-row[data-key='group.G1000010']";
            expect(shell,"Loopback message list", "document.querySelector("+JSONObject.quote(group)+")"
                    +" && document.querySelector('#home .top-face .face') && document.querySelector('#feed .msg-search')");
            int y = windowTop();
            JSONArray geometry = new JSONArray(eval(shell,"(()=>{const top=s=>document.querySelector(s).getBoundingClientRect().top;"
                    +"return [parseFloat(getComputedStyle(document.documentElement).fontSize),devicePixelRatio,"
                    +"top('#home .top'),top('#home .top-face .face'),top('#feed .msg-search')]})()"));
            double rem = geometry.getDouble(0), scale = geometry.getDouble(1);
            double bar = geometry.getDouble(2), face = geometry.getDouble(3), search = geometry.getDouble(4);
            // 1.10rem header, 0.76rem centered avatar and 0.24rem search margin.
            if (Math.abs(bar)>1 || Math.abs(face-0.17*rem)>1.5 || Math.abs(search-1.34*rem)>1.5)
                throw new AssertionError("Unexpected message geometry [rem,scale,bar,face,search] "+geometry);
            checks++;
            measurements.append(" statusBarPx=").append(y).append(" webViewY=").append(y)
                    .append(" toolbarY=").append(y+Math.round(bar*scale))
                    .append(" avatarY=").append(y+Math.round(face*scale))
                    .append(" searchY=").append(y+Math.round(search*scale));
            if (screenshots) capture("window-messages");
            click(shell,group);
            expect(shell,"Group toolbar at the content origin",
                    "Math.abs(document.querySelector('.ec-toolbar')?.getBoundingClientRect().top)<=1");
            double chat = Double.parseDouble(eval(shell,"document.querySelector('.ec-toolbar').getBoundingClientRect().top"));
            measurements.append(" chatToolbarY=").append(windowTop()+Math.round(chat*scale));
            // Wait for the initial bottom scroll and role badges before touching the last message.
            String avatar=".ec-log .ec-row:last-child:not(.ec-mine) > .face";
            expect(shell,"Received avatar ready for touch","(()=>{const a=document.querySelector('"+avatar+"'),"
                    +"r=a?.getBoundingClientRect();return r && a.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))})()");
            Thread.sleep(450);
            int fullHeight=ui(shell::getHeight);
            hold(avatar);
            expect(shell,"Avatar hold focuses the draft at the new chip","document.activeElement===document.querySelector('.ec-draft')"
                    +" && document.querySelector('.ec-draft-mention') && !document.querySelector('.ec-at-picker')");
            Callable<Boolean> keyboardVisible=()->ui(()->shell.getHeight()<fullHeight-80 ||
                    android.os.Build.VERSION.SDK_INT>=30 && shell.getRootWindowInsets().isVisible(android.view.WindowInsets.Type.ime()));
            until("Keyboard shown after avatar hold",keyboardVisible);
            measurements.append(" keyboardShown=true");
            eval(shell,"document.execCommand('insertText',false,'@')");
            String candidate=".ec-at-list [data-at-index]";
            expect(shell,"Member list opens with keyboard visible","document.querySelector('"+candidate+"')");
            Thread.sleep(250);
            if (screenshots) capture("mention-ime");
            touch(candidate,60);
            expect(shell,"Touch selection keeps focus and both chips","document.querySelectorAll('.ec-draft-mention').length===2"
                    +" && document.activeElement===document.querySelector('.ec-draft') && !document.querySelector('.ec-at-picker')");
            until("Keyboard still visible after choosing a member",keyboardVisible);
            eval(shell,"document.activeElement.blur()");
            until("Keyboard hidden before return gesture",()->!keyboardVisible.call());
            float[] swipes = {.58f,.40f,.72f};
            for (int i=0;i<swipes.length;i++) {
                eval(shell,"window.returnTrace={frames:0,flash:false,maxGap:0};"
                        +"window.addEventListener('pointerup',()=>{const page=document.querySelector('.ec-chat'),t=performance.now();"
                        +"let previous=t,left=innerWidth*.25;requestAnimationFrame(function frame(){"
                        +"const now=performance.now();returnTrace.maxGap=Math.max(returnTrace.maxGap,Math.round(now-previous));previous=now;"
                        +"if(!page.isConnected){returnTrace.elapsed=Math.round(now-t);return}"
                        +"const x=page.getBoundingClientRect().left;if(x<left-1)returnTrace.flash=true;"
                        +"left=x;returnTrace.frames++;requestAnimationFrame(frame)})},{once:true})");
                dragChat(swipes[i],MotionEvent.ACTION_UP,false);
                expect(shell,"No outgoing frame jumps back after release",
                        "returnTrace.elapsed>0 && !returnTrace.flash && !document.querySelector('.chat-shade,.chat-sliding')");
                boolean last = i==swipes.length-1;
                touch(last ? "#home .top-plus" : group,50);
                expect(shell,"First tap after animated return",
                        last ? "document.querySelector('.sheet')" : "document.querySelector('.ec-chat .ec-scroll')");
                measurements.append(" returnMs=").append(eval(shell,"returnTrace.elapsed"))
                        .append(" frames=").append(eval(shell,"returnTrace.frames"))
                        .append(" maxGapMs=").append(eval(shell,"returnTrace.maxGap"));
            }
            return checks;
        } finally {
            if (activity!=null) {
                runner.runOnMainSync(activity::finishAndRemoveTask);
                runner.waitForIdleSync();
            }
        }
    }

    private int windowTop() throws Exception {
        int y = ui(() -> {
            int[] location = new int[2];
            shell.getLocationInWindow(location);
            int status = shell.getRootWindowInsets().getSystemWindowInsetTop();
            if (status<=0 || location[1]!=status)
                throw new AssertionError("Status bar="+status+"px, WebView Y="+location[1]+"px");
            return location[1];
        });
        checks++;
        return y;
    }

    int run(boolean screenshots) throws Exception {
        try {
            ui(() -> {create(); return null;});
            // Reuse the second loopback site's session between the login and resume phases.
            click(shell,".nav [data-idx='3']");
            expect(shell,"Plugins subtitle has no site address","document.querySelector('.overview-header .cut')?.textContent==='星海Elaina'");
            click(shell,"#feed [data-kind=plugin]");
            expect(shell,"Filtered plugin list","document.querySelectorAll('#feed .panel-row').length===3");
            holdAvatar();
            click(shell,".bot-picker [data-do=back]");
            expect(shell,"Close picker on plugins without changing filter","document.querySelector('#feed [data-kind=plugin].selected')"
                    +" && !document.querySelector('#pages .layer') && App.bot.appid==='100001'");
            eval(shell,"const feed=document.querySelector('#feed');feed.scrollTop=50;window.previousY=feed.scrollTop");
            expect(shell,"List scrolled","previousY>0");
            open("mobile-test","PANEL");
            expect(panel,"Preserve original wide layout","getComputedStyle(document.body).minWidth==='1080px'");
            switchMode(true);
            click(panel,"[data-ec-tab]:nth-child(2)");
            expect(panel,"Embedded action","document.querySelector('#result').textContent==='ok'");
            click(shell,".panel-bar [data-panel=refresh]");
            expect(panel,"Inline refresh","document.querySelector('#result')?.textContent==='' && document.body.dataset.platform==='Linux'");
            checkMode(false);
            LinkSmoke.swipeEdge(runner,root);
            returned("document.querySelector('#feed [data-kind=plugin].selected') && Math.abs(document.querySelector('#feed').scrollTop-previousY)<2");
            if ("true".equals(eval(shell,"!!document.querySelector(\"#feed [data-route='custom/starrail']\")")))
                starRail(screenshots);
            click(shell,"#feed [data-kind=module]");
            open("module-test","MODULE");
            height = 640;
            checkLayout();
            checkMode(false);
            if (screenshots) capture("module-original");
            dragSwitch();
            switchMode(true);
            if (screenshots) capture("module");
            switchMode(false);
            expect(panel,"Restored original table and sidebar",
                    "getComputedStyle(document.querySelector('table')).display==='table' && "
                    +"document.querySelector('aside nav button').offsetWidth>0 && !document.querySelector('[data-ec-label],[data-ec-tabs]')");
            click(shell,".panel-bar [data-panel=back]");
            returned("document.querySelector('#feed [data-kind=module].selected')");
            if (screenshots) capture("catalog");
            editInPlace(screenshots);
            marketExit(screenshots);
            open("module-test","MODULE");
            click(shell,".nav [data-idx='0']");
            returned("document.querySelector('#feed .dialog-row') && App.bot.appid==='100001'");
            int normalBar=ui(()->activity.getWindow().getStatusBarColor());
            holdAvatar();
            pickerEdges(360,640);
            until("Picker dims the Android status bar",()->ui(()->activity.getWindow().getStatusBarColor()!=normalBar));
            if (screenshots) capture("bot-picker");
            pickerEdges(600,1040);
            if (screenshots) capture("bot-picker-wide");
            pickerEdges(360,640);
            runner.runOnMainSync(activity::onBackPressed);
            expect(shell,"Dismiss picker without switching", "!document.querySelector('#pages .layer') && App.bot.appid==='100001'");
            until("Closing picker restores the Android status bar",()->ui(()->activity.getWindow().getStatusBarColor()==normalBar));
            navigationMotion();
            pinDialogs(screenshots);
            swipeBackFromChat(screenshots);
            statistics(screenshots);
            click(shell,".nav [data-idx='2']");
            click(shell,".shortcuts [data-do=notices]");
            expect(shell,"Full OpenID and short action at 360dp",
                    "document.querySelector('.notice-kind')?.textContent==='进群' && "
                    +"document.querySelector('.notice-id').textContent.length===32 && "
                    +"[...document.querySelectorAll('.notice-main')].every(el=>el.scrollWidth<=el.clientWidth+1)");
            if (screenshots) capture("notices");
            click(shell,"#pages .layer [data-do=back]");
            contactPages(screenshots);
            holdReceivedMessage(screenshots);
            voiceMessages(screenshots);
            videoMessages(screenshots);
            return checks;
        } finally {
            if (activity!=null) ui(() -> {runner.callActivityOnDestroy(activity);return null;});
        }
    }
}
