package cn.elaina.client;

import android.animation.Animator;
import android.animation.AnimatorListenerAdapter;
import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.view.MotionEvent;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;

/** Web documents handle their own horizontal scroll and pinch, except for a right drag from the left edge. */
final class BackSwipeLayout extends FrameLayout {
    private final float dp;
    private final Paint ink = new Paint(Paint.ANTI_ALIAS_FLAG);
    private Runnable back;
    private ValueAnimator animation;
    private boolean candidate, dragging, awaitingBack;
    private float startX, startY, offset, speed;
    private long last;

    BackSwipeLayout(Context context) {
        super(context);
        dp = getResources().getDisplayMetrics().density;
        setBackgroundColor(0xffeff3ff);
        ink.setStrokeCap(Paint.Cap.ROUND);
        ink.setStrokeWidth(2.5f*dp);
        ink.setColor(0xff4776ab);
    }

    void setBackAction(Runnable action) {
        reset();
        back = action;
    }

    private void move(float x) {
        offset = Math.max(0, Math.min(getWidth(), x));
        for (int i=0; i<getChildCount(); i++) getChildAt(i).setTranslationX(offset);
        invalidate();
    }

    @Override protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        if (offset <= 0) return;
        float x = Math.min(offset/2,32*dp), y = getHeight()/2f;
        canvas.drawLine(x+4*dp,y-8*dp,x-4*dp,y,ink);
        canvas.drawLine(x+4*dp,y+8*dp,x-4*dp,y,ink);
    }

    private void reset() {
        candidate = dragging = awaitingBack = false;
        if (animation != null) {
            animation.removeAllListeners();
            animation.cancel();
            animation = null;
        }
        if (offset!=0) move(0);
    }

    // WebView navigation is asynchronous. Keep the old document offscreen
    // until the host has handled back, including a return from the background.
    void revealDestination() {
        if (!awaitingBack) return;
        awaitingBack = false;
        move(0);
    }

    private void settle(boolean commit) {
        candidate = dragging = false;
        animation = ValueAnimator.ofFloat(offset,commit ? getWidth() : 0);
        animation.setDuration(180);
        animation.setInterpolator(new DecelerateInterpolator());
        animation.addUpdateListener(a -> move((float)a.getAnimatedValue()));
        animation.addListener(new AnimatorListenerAdapter() {
            @Override public void onAnimationEnd(Animator a) {
                animation = null;
                if (commit && back!=null) {
                    awaitingBack = true;
                    back.run();
                } else move(0);
            }
        });
        animation.start();
    }

    @Override public boolean dispatchTouchEvent(MotionEvent event) {
        if (back==null) return super.dispatchTouchEvent(event);
        int action = event.getActionMasked();
        if (animation!=null) {
            if (action!=MotionEvent.ACTION_DOWN) return true;
            animation.end();
        }
        long time = event.getEventTime();
        if (action==MotionEvent.ACTION_DOWN) {
            reset();
            startX = event.getX();
            startY = event.getY();
            last = time;
            speed = 0;
            int left = getChildAt(getChildCount()-1).getLeft();
            candidate = startX>=left && startX-left<=40*dp;
        } else if (event.getPointerCount()>1 || action==MotionEvent.ACTION_CANCEL) {
            candidate = false;
            if (dragging) {
                settle(false);
                return true;
            }
        } else if (action==MotionEvent.ACTION_MOVE && candidate) {
            float dx = event.getX()-startX, dy = event.getY()-startY;
            if (!dragging && Math.hypot(dx,dy)>=12*dp) {
                if (dx<Math.abs(dy)*1.45f || time-event.getDownTime()>440) candidate = false;
                else {
                    dragging = true;
                    MotionEvent cancel = MotionEvent.obtain(event);
                    cancel.setAction(MotionEvent.ACTION_CANCEL);
                    super.dispatchTouchEvent(cancel);
                    cancel.recycle();
                }
            }
            if (dragging) {
                if (time>last) speed = (dx-offset)/(time-last)/dp;
                last = time;
                move(dx);
                return true;
            }
        } else if (action==MotionEvent.ACTION_UP && dragging) {
            if (time-last>100) speed=0;
            settle(speed>-.5f && (offset>=getWidth()/3f || (offset>=48*dp && speed>.7f)));
            return true;
        }
        return super.dispatchTouchEvent(event);
    }

    @Override protected void onDetachedFromWindow() {
        reset();
        super.onDetachedFromWindow();
    }
}
