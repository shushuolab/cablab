package cn.cablab.community;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.graphics.SweepGradient;
import android.graphics.drawable.AdaptiveIconDrawable;
import android.graphics.drawable.Drawable;
import android.os.Build;
import android.view.Gravity;
import android.view.View;
import android.view.animation.LinearInterpolator;
import android.widget.FrameLayout;

/** Native loading cover; light travels along the stationary launcher's rounded-square border. */
final class ResourceLoadingView extends FrameLayout {
    private final HaloView halo;
    private final FrameLayout mark;
    private final int[] windowPosition = new int[2];
    private final int[] coverPosition = new int[2];
    private boolean active = true;

    ResourceLoadingView(Context context) {
        super(context);
        setBackgroundColor(Color.WHITE);
        setClickable(true);
        setContentDescription("正在加载网页");
        setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_YES);
        setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);

        mark = new FrameLayout(context);
        addView(mark, new FrameLayout.LayoutParams(dp(96), dp(96), Gravity.CENTER));
        halo = new HaloView(context);
        mark.addView(halo, new FrameLayout.LayoutParams(-1, -1));
        View logo = new LauncherLogoView(context);
        mark.addView(logo, new FrameLayout.LayoutParams(dp(72), dp(72), Gravity.CENTER));
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    @Override
    protected void onLayout(boolean changed, int left, int top, int right, int bottom) {
        super.onLayout(changed, left, top, right, bottom);
        // The cover starts below the toolbar. Keep the mark at the window's center,
        // while leaving the toolbar itself available for back/close during loading.
        View window = getRootView();
        window.getLocationOnScreen(windowPosition);
        getLocationOnScreen(coverPosition);
        mark.setTranslationX(windowPosition[0] + window.getWidth() / 2f
                - coverPosition[0] - getWidth() / 2f);
        mark.setTranslationY(windowPosition[1] + window.getHeight() / 2f
                - coverPosition[1] - getHeight() / 2f);
    }

    void setActive(boolean value) {
        active = value;
        updateAnimation();
    }

    @Override
    public void onVisibilityAggregated(boolean visible) {
        super.onVisibilityAggregated(visible);
        updateAnimation();
    }

    @Override
    protected void onDetachedFromWindow() {
        halo.stop();
        super.onDetachedFromWindow();
    }

    private void updateAnimation() {
        if (halo == null) return;
        boolean animate = active && isShown()
                && (Build.VERSION.SDK_INT < 26 || ValueAnimator.areAnimatorsEnabled());
        if (animate) halo.start();
        else halo.stop();
    }

    private static final class LauncherLogoView extends View {
        private final Drawable icon;
        private final Path clip = new Path();

        LauncherLogoView(Context context) {
            super(context);
            icon = context.getDrawable(R.mipmap.ic_launcher).mutate();
            setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        @Override
        protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
            icon.setBounds(0, 0, width, height);
            clip.reset();
            clip.addRoundRect(0, 0, width, height, width / 4f, height / 4f, Path.Direction.CW);
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            canvas.save();
            canvas.clipPath(clip);
            if (Build.VERSION.SDK_INT >= 26 && icon instanceof AdaptiveIconDrawable) {
                // Reuse the launcher's layer bounds and mark proportions, with our rounded-square mask.
                AdaptiveIconDrawable adaptive = (AdaptiveIconDrawable) icon;
                adaptive.getBackground().draw(canvas);
                adaptive.getForeground().draw(canvas);
            } else {
                icon.draw(canvas);
            }
            canvas.restore();
        }
    }

    private static final class HaloView extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF ring = new RectF();
        private final Matrix lightRotation = new Matrix();
        private SweepGradient light;
        private float radius;
        private ValueAnimator animator;
        private float angle;

        HaloView(Context context) {
            super(context);
            setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            paint.setStyle(Paint.Style.STROKE);
            paint.setStrokeCap(Paint.Cap.ROUND);
        }

        @Override
        protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
            float density = getResources().getDisplayMetrics().density;
            float inset = (width - 72 * density) / 2f - 3 * density;
            ring.set(inset, inset, width - inset, height - inset);
            radius = 21 * density;
            int primary = getContext().getColor(R.color.colorPrimary);
            paint.setColor(primary);
            light = new SweepGradient(width / 2f, height / 2f,
                    new int[] { primary & 0x00ffffff, (primary & 0x00ffffff) | 0x33000000,
                            primary, primary & 0x00ffffff },
                    new float[] { 0f, 0.6f, 0.94f, 1f });
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            float density = getResources().getDisplayMetrics().density;
            paint.setShader(null);
            paint.setAlpha(24);
            paint.setStrokeWidth(density);
            canvas.drawRoundRect(ring, radius, radius, paint);
            // Move only the light; the border stays aligned with the logo at every corner.
            lightRotation.setRotate(angle, getWidth() / 2f, getHeight() / 2f);
            light.setLocalMatrix(lightRotation);
            paint.setShader(light);
            paint.setAlpha(28);
            paint.setStrokeWidth(6 * density);
            canvas.drawRoundRect(ring, radius, radius, paint);
            paint.setAlpha(255);
            paint.setStrokeWidth(2 * density);
            canvas.drawRoundRect(ring, radius, radius, paint);
        }

        void start() {
            if (animator != null) return;
            animator = ValueAnimator.ofFloat(0f, 360f);
            animator.setDuration(1400);
            animator.setInterpolator(new LinearInterpolator());
            animator.setRepeatCount(ValueAnimator.INFINITE);
            animator.addUpdateListener(value -> {
                angle = (float) value.getAnimatedValue();
                invalidate();
            });
            animator.start();
        }

        void stop() {
            if (animator == null) return;
            animator.cancel();
            animator = null;
        }
    }
}
