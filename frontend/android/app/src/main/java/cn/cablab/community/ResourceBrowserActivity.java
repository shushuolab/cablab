package cn.cablab.community;

import android.annotation.SuppressLint;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Message;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import androidx.activity.OnBackPressedCallback;
import androidx.appcompat.app.AppCompatActivity;
import androidx.appcompat.widget.Toolbar;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;

/** Public resource reader, isolated from the app WebView and its Capacitor bridge. */
public class ResourceBrowserActivity extends AppCompatActivity {
    private WebView webView;
    private LinearLayout errorView;
    private TextView errorMessage;
    private ResourceLoadingView loadingView;
    private final Handler loadingHandler = new Handler(Looper.getMainLooper());
    private long loadId;
    private boolean loading;
    private static final long LOAD_TIMEOUT_MS = 30000;
    // Inspect the first viewport without injecting a bridge or altering the site's requests.
    private static final String FIRST_SCREEN_READY = "(function(){"
            + "if(document.readyState!=='complete'||!document.body)return false;"
            + "if(document.fonts&&document.fonts.status==='loading')return false;"
            + "return Array.from(document.images).every(function(img){"
            + "var r=img.getBoundingClientRect();"
            + "return img.complete||r.width===0||r.height===0||r.bottom<=0||r.right<=0"
            + "||r.top>=innerHeight||r.left>=innerWidth;});})()";
    private FrameLayout content;
    private View fullscreen;
    private WebChromeClient.CustomViewCallback fullscreenCallback;
    private String initialUrl;
    private boolean pageFailed;

    static boolean isResourceUrl(String value) {
        if (value == null) return false;
        Uri uri = Uri.parse(value);
        return ("https".equals(uri.getScheme()) || "http".equals(uri.getScheme()))
                && uri.getHost() != null && !uri.getHost().isEmpty()
                && uri.getPort() == -1 && uri.getUserInfo() == null;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        initialUrl = getIntent().getStringExtra("url");
        if (!isResourceUrl(initialUrl)) { finish(); return; }
        getWindow().setStatusBarColor(Color.WHITE);
        getWindow().setNavigationBarColor(Color.WHITE);
        WindowInsetsControllerCompat bars = WindowCompat.getInsetsController(getWindow(), getWindow().getDecorView());
        bars.setAppearanceLightStatusBars(true);
        bars.setAppearanceLightNavigationBars(true);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.WHITE);
        if (Build.VERSION.SDK_INT >= 35) {
            WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
            ViewCompat.setOnApplyWindowInsetsListener(root, (view, insets) -> {
                androidx.core.graphics.Insets system = insets.getInsets(
                        WindowInsetsCompat.Type.systemBars() | WindowInsetsCompat.Type.displayCutout());
                view.setPadding(system.left, system.top, system.right, system.bottom);
                return insets;
            });
        }
        Toolbar toolbar = new Toolbar(this);
        toolbar.setBackgroundColor(Color.WHITE);
        toolbar.setTitleTextColor(Color.rgb(30, 41, 59));
        toolbar.setTitle(getIntent().getStringExtra("title"));
        toolbar.setNavigationIcon(androidx.appcompat.R.drawable.abc_ic_ab_back_material);
        toolbar.setNavigationContentDescription("返回");
        toolbar.setNavigationOnClickListener(view -> goBack());
        toolbar.getMenu().add("关闭").setShowAsAction(android.view.MenuItem.SHOW_AS_ACTION_ALWAYS);
        toolbar.setOnMenuItemClickListener(item -> { finish(); return true; });
        root.addView(toolbar, new LinearLayout.LayoutParams(-1, dp(56)));
        content = new FrameLayout(this);
        root.addView(content, new LinearLayout.LayoutParams(-1, 0, 1));
        webView = new WebView(this);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        content.addView(webView, new FrameLayout.LayoutParams(-1, -1));
        loadingView = new ResourceLoadingView(this);
        content.addView(loadingView, new FrameLayout.LayoutParams(-1, -1));
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setSupportMultipleWindows(true);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setMediaPlaybackRequiresUserGesture(true);
        errorView = new LinearLayout(this);
        errorView.setOrientation(LinearLayout.VERTICAL);
        errorView.setGravity(Gravity.CENTER);
        errorView.setBackgroundColor(Color.WHITE);
        errorMessage = new TextView(this);
        errorMessage.setTextSize(17);
        errorMessage.setTextColor(Color.rgb(30, 41, 59));
        errorView.addView(errorMessage);
        Button retry = new Button(this);
        retry.setText("重新加载");
        retry.setOnClickListener(view -> {
            beginLoading();
            webView.loadUrl(isResourceUrl(webView.getUrl()) ? webView.getUrl() : initialUrl);
        });
        errorView.addView(retry);
        errorView.setVisibility(View.GONE);
        content.addView(errorView, new FrameLayout.LayoutParams(-1, -1));
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return !isResourceUrl(request.getUrl().toString());
            }
            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                beginLoading();
            }
            @Override
            public void onPageFinished(WebView view, String url) {
                if (url.equals(view.getUrl()) && !pageFailed && loading) checkFirstScreen(loadId);
            }
            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) showError();
            }
            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse error) {
                if (request.isForMainFrame() && error.getStatusCode() >= 400) showError();
            }
        });
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onCreateWindow(WebView view, boolean dialog, boolean gesture, Message message) {
                if (!gesture) return false;
                WebView popup = new WebView(ResourceBrowserActivity.this);
                popup.setWebViewClient(new WebViewClient() {
                    @Override
                    public boolean shouldOverrideUrlLoading(WebView target, WebResourceRequest request) {
                        String url = request.getUrl().toString();
                        if (isResourceUrl(url)) webView.loadUrl(url);
                        target.destroy();
                        return true;
                    }
                });
                ((WebView.WebViewTransport) message.obj).setWebView(popup);
                message.sendToTarget();
                return true;
            }
            @Override
            public void onShowCustomView(View view, CustomViewCallback callback) {
                if (fullscreen != null) { callback.onCustomViewHidden(); return; }
                fullscreen = view;
                fullscreenCallback = callback;
                content.addView(view, new FrameLayout.LayoutParams(-1, -1));
            }
            @Override
            public void onHideCustomView() { hideFullscreen(); }
        });
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() { goBack(); }
        });
        setContentView(root);
        beginLoading();
        if (state == null || webView.restoreState(state) == null) webView.loadUrl(initialUrl);
    }

    private void beginLoading() {
        loadingHandler.removeCallbacksAndMessages(null);
        long id = ++loadId;
        loading = true;
        pageFailed = false;
        errorView.setVisibility(View.GONE);
        loadingView.setVisibility(View.VISIBLE);
        webView.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS);
        loadingHandler.postDelayed(() -> {
            if (!isCurrentLoad(id)) return;
            showError("加载时间较长，请重试");
            webView.stopLoading();
        }, LOAD_TIMEOUT_MS);
    }

    private boolean isCurrentLoad(long id) {
        return id == loadId && loading && !pageFailed && !isFinishing() && !isDestroyed();
    }

    private void checkFirstScreen(long id) {
        if (!isCurrentLoad(id)) return;
        webView.evaluateJavascript(FIRST_SCREEN_READY, result -> {
            if (!isCurrentLoad(id)) return;
            if (!"true".equals(result)) {
                loadingHandler.postDelayed(() -> checkFirstScreen(id), 100);
                return;
            }
            // onPageFinished alone does not guarantee the next WebView frame is ready.
            webView.postVisualStateCallback(id, new WebView.VisualStateCallback() {
                @Override
                public void onComplete(long requestId) {
                    if (!isCurrentLoad(requestId)) return;
                    loading = false;
                    loadingHandler.removeCallbacksAndMessages(null);
                    loadingView.setVisibility(View.GONE);
                    webView.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_AUTO);
                }
            });
        });
    }

    private void showError() {
        showError("页面暂时无法打开");
    }

    private void showError(String message) {
        pageFailed = true;
        loading = false;
        loadingHandler.removeCallbacksAndMessages(null);
        loadingView.setVisibility(View.GONE);
        errorMessage.setText(message);
        errorView.setVisibility(View.VISIBLE);
    }

    private void hideFullscreen() {
        if (fullscreen == null) return;
        content.removeView(fullscreen);
        fullscreen = null;
        if (fullscreenCallback != null) fullscreenCallback.onCustomViewHidden();
        fullscreenCallback = null;
    }

    private void goBack() {
        if (fullscreen != null) hideFullscreen();
        else if (webView.canGoBack()) webView.goBack();
        else finish();
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        if (webView != null) webView.saveState(state);
    }

    @Override
    protected void onPause() {
        if (loadingView != null) loadingView.setActive(false);
        if (webView != null) webView.onPause();
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webView != null) webView.onResume();
        if (loadingView != null) loadingView.setActive(true);
    }

    @Override
    protected void onDestroy() {
        ++loadId;
        loadingHandler.removeCallbacksAndMessages(null);
        if (loadingView != null) loadingView.setActive(false);
        hideFullscreen();
        if (webView != null) {
            ((ViewGroup) webView.getParent()).removeView(webView);
            webView.destroy();
        }
        super.onDestroy();
    }
}
