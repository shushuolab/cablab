package cn.cablab.community;

import static org.junit.Assert.*;

import android.content.Intent;
import android.net.Uri;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import java.util.Collections;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Test;
import org.junit.runner.RunWith;

@RunWith(AndroidJUnit4.class)
public class ResourceBrowserNavigationTest {
    @Test
    public void acceptsWebResourcesFromAnySourceWithOriginalQuery() {
        for (String url : new String[] {
                "https://www.zhihu.com/question/123?utm_source=cablab#answer",
                "https://example.org/article", "http://example.org/article",
                "https://mp.weixin.qq.com/s/example", "https://www.bilibili.com/video/BV1uh411t7hp"
        }) {
            assertTrue(url, ResourceBrowserActivity.isResourceUrl(url));
        }
    }

    @Test
    public void rejectsNonWebAddressesCredentialsAndCustomPorts() {
        for (String url : new String[] {
                null, "", "https://", "https:///article", "file:///etc/passwd",
                "content://example/article", "javascript:alert(1)", "data:text/html,hello",
                "weixin://dl/business/?ticket=x", "bilibili://video/123",
                "intent://article/#Intent;scheme=https;end", "https://user:pass@example.org/article",
                "https://example.org:8443/article", "//example.org/article"
        }) {
            assertFalse(url, ResourceBrowserActivity.isResourceUrl(url));
        }
    }

    @Test
    public void readerKeepsWebNavigationInternalAndHasNoAppBridge() throws Exception {
        Intent intent = new Intent(InstrumentationRegistry.getInstrumentation().getTargetContext(),
                ResourceBrowserActivity.class);
        intent.putExtra("url", "https://example.org/article?utm_source=cablab");
        intent.putExtra("title", "阅读回归");
        CountDownLatch evaluated = new CountDownLatch(1);
        AtomicReference<String> bridge = new AtomicReference<>();
        try (ActivityScenario<ResourceBrowserActivity> scenario = ActivityScenario.launch(intent)) {
            scenario.onActivity(activity -> {
                assertFalse(activity.isFinishing());
                WebView reader = findWebView(activity.getWindow().getDecorView());
                assertNotNull(reader);
                reader.stopLoading();
                assertFalse(reader.getSettings().getAllowFileAccess());
                assertFalse(reader.getSettings().getAllowContentAccess());
                for (String url : new String[] {
                        "https://another.example/page?utm_source=cablab", "http://example.org/next"
                }) {
                    assertFalse(reader.getWebViewClient().shouldOverrideUrlLoading(reader, request(url)));
                }
                for (String url : new String[] {
                        "weixin://dl/business/?ticket=x", "bilibili://video/123", "file:///etc/passwd",
                        "intent://article/#Intent;scheme=https;end"
                }) {
                    assertTrue(reader.getWebViewClient().shouldOverrideUrlLoading(reader, request(url)));
                }
                reader.evaluateJavascript("typeof window.Capacitor + ':' + typeof window.androidBridge", value -> {
                    bridge.set(value);
                    evaluated.countDown();
                });
            });
            assertTrue(evaluated.await(10, TimeUnit.SECONDS));
            assertEquals("\"undefined:undefined\"", bridge.get());
        }
    }

    private static WebView findWebView(View view) {
        if (view instanceof WebView) return (WebView) view;
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) {
                WebView result = findWebView(group.getChildAt(i));
                if (result != null) return result;
            }
        }
        return null;
    }

    private static WebResourceRequest request(String url) {
        return new WebResourceRequest() {
            public Uri getUrl() { return Uri.parse(url); }
            public boolean isForMainFrame() { return true; }
            public boolean isRedirect() { return false; }
            public boolean hasGesture() { return true; }
            public String getMethod() { return "GET"; }
            public Map<String, String> getRequestHeaders() { return Collections.emptyMap(); }
        };
    }
}
