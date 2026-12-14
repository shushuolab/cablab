package cn.cablab.community;

import android.animation.Animator;
import android.animation.AnimatorListenerAdapter;
import android.animation.ObjectAnimator;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.view.animation.AccelerateInterpolator;
import android.view.animation.PathInterpolator;

import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsControllerCompat;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {

    /** Easing curve matching CSS cubic-bezier(0.25, 0.46, 0.45, 0.94). */
    private static final PathInterpolator SPLASH_EASE =
            new PathInterpolator(0.25f, 0.46f, 0.45f, 0.94f);

    private final Handler splashHandler = new Handler(Looper.getMainLooper());
    private View splashOverlay;
    private ObjectAnimator exitAnimator;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        registerPlugin(LessonDisplayPlugin.class);
        registerPlugin(ResourceBrowserPlugin.class);
        super.onCreate(savedInstanceState);

        // Kill the overscroll "rubber band" (Android 12+ stretch / older glow)
        // for the whole app. The effect is drawn by the WebView view itself,
        // so CSS overscroll-behavior alone does not suppress it on every
        // WebView version; OVER_SCROLL_NEVER disables it at the source.
        bridge.getWebView().setOverScrollMode(View.OVER_SCROLL_NEVER);

        Window window = getWindow();

        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.VANILLA_ICE_CREAM) {
            // Android <=14: force the classic letterboxed layout. Opaque white
            // system bars, window never extends into the display cutout, so
            // page content can't slide under the notch even when the WebView
            // (<140) reports env(safe-area-inset-*) as 0. Set explicitly here
            // rather than relying on the theme: postSplashScreenTheme is
            // applied via setTheme() and does not reliably re-apply window
            // attributes. On Android 15+ edge-to-edge is enforced and
            // Capacitor's SystemBars plugin supplies the insets instead.
            window.setStatusBarColor(Color.WHITE);
            window.setNavigationBarColor(Color.WHITE);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                WindowManager.LayoutParams lp = window.getAttributes();
                lp.layoutInDisplayCutoutMode =
                        WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_DEFAULT;
                window.setAttributes(lp);
            }
        }

        // Dark icons on white background (matches app's white theme).
        WindowInsetsControllerCompat controller =
                WindowCompat.getInsetsController(window, window.getDecorView());
        controller.setAppearanceLightStatusBars(true);
        controller.setAppearanceLightNavigationBars(true);

        // Show splash overlay only on cold start (not on activity recreation).
        if (savedInstanceState == null) {
            installSplashOverlay();
        }
    }

    /**
     * Launch splash overlay.
     *
     * Shown once per cold start, on top of everything. The native system splash
     * is a plain white screen (transparent icon) which blends seamlessly into
     * this overlay; the tagline fades in with a gentle rise in purple, then the
     * overlay fades out. Tap anywhere to skip.
     *
     * Timeline (matches the previous React/CSS implementation exactly):
     *   100ms  - text fade-in + rise 8dp (800ms, custom ease)
     *   600ms  - line scaleX 0->1 (800ms, custom ease)
     *   2600ms - overlay fade-out (500ms, ease-in)
     *   3100ms - remove overlay
     *   tap    - skip: 200ms fade-out
     */
    private void installSplashOverlay() {
        ViewGroup decorView = (ViewGroup) getWindow().getDecorView();
        splashOverlay = LayoutInflater.from(this)
                .inflate(R.layout.splash_overlay, decorView, false);

        View quote = splashOverlay.findViewById(R.id.splash_quote);
        View line = splashOverlay.findViewById(R.id.splash_line);

        decorView.addView(splashOverlay);

        // 8dp converted to pixels for translationY start position.
        float riseDistancePx = 8f * getResources().getDisplayMetrics().density;

        // Wait for layout pass, then start the animation timeline.
        splashOverlay.post(() -> {
            // Set line pivot to center so scaleX expands from the middle.
            line.setPivotX(line.getWidth() / 2f);
            line.setPivotY(line.getHeight() / 2f);
            // --- Text: fade in (alpha 0->1) + rise (translationY 8dp->0) ---
            ObjectAnimator textAlpha = ObjectAnimator.ofFloat(quote, View.ALPHA, 0f, 1f);
            ObjectAnimator textRise = ObjectAnimator.ofFloat(quote, View.TRANSLATION_Y, riseDistancePx, 0f);
            textAlpha.setDuration(800);
            textAlpha.setInterpolator(SPLASH_EASE);
            textAlpha.setStartDelay(100);
            textRise.setDuration(800);
            textRise.setInterpolator(SPLASH_EASE);
            textRise.setStartDelay(100);
            textAlpha.start();
            textRise.start();

            // --- Line: scaleX 0->1 from center pivot ---
            ObjectAnimator lineScale = ObjectAnimator.ofFloat(line, View.SCALE_X, 0f, 1f);
            lineScale.setDuration(800);
            lineScale.setInterpolator(SPLASH_EASE);
            lineScale.setStartDelay(600);
            lineScale.start();

            // --- Exit: overlay fade out at 2600ms ---
            splashHandler.postDelayed(this::startExitAnimation, 2600);
        });

        // Tap anywhere to skip.
        splashOverlay.setOnClickListener(v -> skipSplash());
    }

    private void startExitAnimation() {
        if (splashOverlay == null) return;
        exitAnimator = ObjectAnimator.ofFloat(splashOverlay, View.ALPHA, 1f, 0f);
        exitAnimator.setDuration(500);
        exitAnimator.setInterpolator(new AccelerateInterpolator());
        exitAnimator.addListener(new AnimatorListenerAdapter() {
            @Override
            public void onAnimationEnd(Animator animation) {
                removeSplashOverlay();
            }
        });
        exitAnimator.start();
    }

    private void skipSplash() {
        splashHandler.removeCallbacksAndMessages(null);
        if (exitAnimator != null) {
            exitAnimator.cancel();
        }
        if (splashOverlay == null) return;

        exitAnimator = ObjectAnimator.ofFloat(splashOverlay, View.ALPHA, 1f, 0f);
        exitAnimator.setDuration(200);
        exitAnimator.setInterpolator(new AccelerateInterpolator());
        exitAnimator.addListener(new AnimatorListenerAdapter() {
            @Override
            public void onAnimationEnd(Animator animation) {
                removeSplashOverlay();
            }
        });
        exitAnimator.start();
    }

    private void removeSplashOverlay() {
        if (splashOverlay == null) return;
        ViewGroup decorView = (ViewGroup) getWindow().getDecorView();
        decorView.removeView(splashOverlay);
        splashOverlay = null;
        exitAnimator = null;
    }
}
