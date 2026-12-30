package cn.elaina.client;

import android.app.Application;
import android.app.Instrumentation;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ActivityInfo;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.net.Uri;
import android.os.Binder;
import android.os.Build;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebView;
import android.widget.TextView;

import org.json.JSONArray;

import java.io.File;
import java.io.FileOutputStream;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;

/** A fresh instrumentation process for the link viewer. No activity is shown. */
final class LinkSmoke {
    private final Instrumentation runner;
    private LinkActivity activity;
    private View root;
    private WebView web;
    private int checks;

    LinkSmoke(Instrumentation runner) { this.runner=runner; }

    private <T> T ui(Callable<T> action) throws Exception {
        FutureTask<T> task = new FutureTask<>(action);
        runner.runOnMainSync(task);
        return task.get();
    }
    private void check(boolean result,String label) {
        if (!result) throw new AssertionError(label);
        checks++;
    }
    private View find(View v,String name) {
        if (name==null ? v instanceof WebView : name.equals(v.getContentDescription())
                || (v instanceof TextView && name.contentEquals(((TextView)v).getText()))) return v;
        if (v instanceof ViewGroup) {
            ViewGroup group=(ViewGroup)v;
            for (int i=0;i<group.getChildCount();i++) {
                View child=find(group.getChildAt(i),name);
                if (child!=null) return child;
            }
        }
        return null;
    }
    private void layout() {
        float scale = root.getResources().getDisplayMetrics().density;
        int w=Math.round(360*scale), h=Math.round(640*scale);
        root.measure(View.MeasureSpec.makeMeasureSpec(w,View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(h,View.MeasureSpec.EXACTLY));
        root.layout(0,0,w,h);
    }
    private String eval(String js) throws Exception {
        CompletableFuture<String> result=new CompletableFuture<>();
        ui(() -> {layout();web.evaluateJavascript(js,result::complete);return null;});
        return result.get(5,TimeUnit.SECONDS);
    }
    private void expect(String test) throws Exception {
        long end=SystemClock.elapsedRealtime()+10000;
        while (SystemClock.elapsedRealtime()<end) {
            if ("true".equals(eval("Boolean("+test+")"))) { checks++; return; }
            Thread.sleep(70);
        }
        throw new AssertionError(test+" "+eval("[location.pathname,document.title,document.readyState]"));
    }
    // Real taps create user-initiated history entries, including for target=_blank.
    private void tap(String id) throws Exception {
        JSONArray point=new JSONArray(eval("(()=>{const r=document.getElementById('"+id+"').getBoundingClientRect();"
                +"return [(r.x+r.width/2)*devicePixelRatio,(r.y+r.height/2)*devicePixelRatio]})()"));
        long down=SystemClock.uptimeMillis();
        for (int action : new int[]{MotionEvent.ACTION_DOWN,MotionEvent.ACTION_UP}) {
            ui(() -> {
                MotionEvent event=MotionEvent.obtain(down,SystemClock.uptimeMillis(),action,
                        (float)point.getDouble(0),(float)point.getDouble(1),0);
                event.setSource(InputDevice.SOURCE_TOUCHSCREEN);
                try {web.dispatchTouchEvent(event);} finally {event.recycle();}
                return null;
            });
            if (action==MotionEvent.ACTION_DOWN) Thread.sleep(65);
        }
    }
    private void create() throws Exception {
        Context context=runner.getTargetContext();
        Uri uri=Uri.parse("http://127.0.0.1:15200/link-test");
        for (String bad : new String[]{"file:///local","javascript:void(0)","intent://x","mqq://x",
                "http://a:b@127.0.0.1/","https://appassets.androidplatform.net/index.html","https:///missing"})
            check(LinkActivity.intent(context,Uri.parse(bad),null)==null,"Unsupported URL "+bad);
        boolean isolated=Build.VERSION.SDK_INT>=28;
        check((LinkActivity.intent(context,uri,"127.0.0.1")!=null)==isolated,"Protect panel host on Android 8");
        Intent intent=LinkActivity.intent(context,uri,null);
        Class<? extends LinkActivity> target=isolated?LinkActivity.Isolated.class:LinkActivity.class;
        check(intent!=null && target.getName().equals(intent.getComponent().getClassName()),"Explicit in-app activity");
        ActivityInfo info=context.getPackageManager().getActivityInfo(intent.getComponent(),0);
        check(!info.exported && (!isolated || info.processName.endsWith(":links")),"Private link viewer");
        activity=(LinkActivity)runner.newActivity(target,context,new Binder(),(Application)context.getApplicationContext(),
                intent,info,"Web",null,null,null);
        activity.setTheme(info.theme);
        runner.callActivityOnCreate(activity,null);
        root=((ViewGroup)activity.findViewById(android.R.id.content)).getChildAt(0);
        layout();
        web=(WebView)find(root,null);
        check(web!=null && web.getHeight()>0 && !web.getSettings().getAllowFileAccess()
                && !web.getSettings().getAllowContentAccess(),"Separate WebView");
    }
    private void capture() throws Exception {
        Thread.sleep(300);
        ui(() -> {
            layout();
            Bitmap bitmap=Bitmap.createBitmap(root.getWidth(),root.getHeight(),Bitmap.Config.ARGB_8888);
            File target=new File(activity.getExternalFilesDir(null),"link-viewer.png");
            try (FileOutputStream file=new FileOutputStream(target)) {
                root.draw(new Canvas(bitmap));
                bitmap.compress(Bitmap.CompressFormat.PNG,100,file);
            } finally {bitmap.recycle();}
            return null;
        });
    }
    static void swipeEdge(Instrumentation runner, View root) throws Exception {
        long down=SystemClock.uptimeMillis();
        for(int i=0;i<=9;i++){
            int step=i;
            runner.runOnMainSync(()->{
                int action=step==0?MotionEvent.ACTION_DOWN:step==9?MotionEvent.ACTION_UP:MotionEvent.ACTION_MOVE;
                MotionEvent e=MotionEvent.obtain(down,SystemClock.uptimeMillis(),action,
                        root.getWidth()*(.04f+.07f*Math.min(8,step)),root.getHeight()*.4f,0);
                e.setSource(InputDevice.SOURCE_TOUCHSCREEN);
                try { root.dispatchTouchEvent(e); } finally { e.recycle(); }
                if(step==8 && ((ViewGroup)root).getChildAt(0).getTranslationX()<root.getWidth()/2f)
                    throw new AssertionError("Page did not track the edge swipe");
            });
            Thread.sleep(22);
        }
    }
    int run(boolean screenshots) throws Exception {
        String first="document.readyState==='complete' && document.querySelector('#next') && typeof Elaina==='undefined'";
        try {
            ui(() -> {create();return null;});
            expect(first);
            if (screenshots) capture();
            check(ui(() -> find(root,"关闭")!=null && find(root,"链接测试")!=null && find(root,"127.0.0.1:15200")!=null),
                    "Title and actual destination are visible");
            tap("next");
            expect("document.readyState==='complete' && document.querySelector('#detail') && typeof Elaina==='undefined'");
            check(ui(web::canGoBack),"Detail has a previous page");
            ui(() -> find(root,"返回").performClick());
            expect(first);
            eval("window.beforeReload=true");
            ui(() -> find(root,"刷新").performClick());
            expect(first+" && !window.beforeReload");
            tap("blank");
            expect("document.readyState==='complete' && document.querySelector('#detail') && location.pathname==='/link-test/next'");
            check(ui(web::canGoBack),"New-window link has a previous page");
            swipeEdge(runner,root);
            expect(first);
            return checks;
        } finally {
            if (activity!=null) runner.runOnMainSync(() -> runner.callActivityOnDestroy(activity));
        }
    }
}
