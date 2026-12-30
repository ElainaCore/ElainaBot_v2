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

/** Exercise the real activity, native view hierarchy and both renderers offscreen. */
final class EmbeddedSmoke {
    private final Instrumentation runner;
    private MainActivity activity;
    private FrameLayout root;
    private WebView shell, panel;
    private int checks, height = 390;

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
        ViewGroup content = activity.findViewById(android.R.id.content);
        root = (FrameLayout)content.getChildAt(0);
        shell = (WebView)root.getChildAt(0);
        shell.getSettings().setBlockNetworkImage(true);
        layout();
    }

    private void layout() {
        float density = root.getResources().getDisplayMetrics().density;
        int w = Math.round(360*density), h = Math.round(height*density);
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
            Thread.sleep(action==MotionEvent.ACTION_DOWN ? 620 : 150);
        }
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
            runner.runOnMainSync(activity::onBackPressed);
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
            open("module-test","MODULE");
            click(shell,".nav [data-idx='0']");
            returned("document.querySelector('#feed .dialog-row') && App.bot.appid==='100001'");
            holdAvatar();
            if (screenshots) capture("bot-picker");
            runner.runOnMainSync(activity::onBackPressed);
            expect(shell,"Dismiss picker without switching", "!document.querySelector('#pages .layer') && App.bot.appid==='100001'");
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
            return checks;
        } finally {
            if (activity!=null) ui(() -> {runner.callActivityOnDestroy(activity);return null;});
        }
    }
}
