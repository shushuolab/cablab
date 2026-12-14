package cn.cablab.community;

import android.content.Intent;
import androidx.activity.result.ActivityResult;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;

/** A separate, bridge-free WebView for public resources. Resolves when the reader closes. */
@CapacitorPlugin(name = "ResourceBrowser")
public class ResourceBrowserPlugin extends Plugin {
    @PluginMethod
    public void open(PluginCall call) {
        String url = call.getString("url", "");
        if (!ResourceBrowserActivity.isResourceUrl(url)) {
            call.reject("资料地址无效");
            return;
        }
        Intent intent = new Intent(getActivity(), ResourceBrowserActivity.class);
        intent.putExtra("url", url);
        intent.putExtra("title", call.getString("title", "资料"));
        startActivityForResult(call, intent, "browserClosed");
    }

    @ActivityCallback
    private void browserClosed(PluginCall call, ActivityResult result) {
        if (call != null) call.resolve();
    }
}
