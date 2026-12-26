package com.aion.phonebridge;

import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.inputmethodservice.InputMethodService;
import android.os.Build;
import android.text.TextUtils;
import android.util.Base64;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.InputConnection;

import java.nio.charset.StandardCharsets;

/**
 * Offline, zero-permission IME bridge for a dedicated spare phone.
 * Responds only to USB adb-shell broadcasts guarded by android.permission.DUMP.
 */
public class PhoneBridgeImeService extends InputMethodService {
    public static final String ACTION_PING = "com.aion.phonebridge.PING";
    public static final String ACTION_CLIPBOARD_GET = "com.aion.phonebridge.CLIPBOARD_GET";
    public static final String ACTION_CLIPBOARD_SET = "com.aion.phonebridge.CLIPBOARD_SET";
    public static final String ACTION_INPUT_TEXT = "com.aion.phonebridge.INPUT_TEXT";
    private static final String EXTRA_B64 = "b64";
    private static final String SHELL_PERMISSION = "android.permission.DUMP";

    private BroadcastReceiver bridgeReceiver;

    @Override
    public void onCreate() {
        super.onCreate();
        registerBridgeReceiver();
    }

    @Override
    public void onDestroy() {
        unregisterBridgeReceiver();
        super.onDestroy();
    }

    @Override
    public View onCreateInputView() {
        View view = new View(this);
        view.setLayoutParams(new ViewGroup.LayoutParams(1, 1));
        return view;
    }

    @Override
    public boolean onEvaluateFullscreenMode() {
        return false;
    }

    @Override
    public boolean onEvaluateInputViewShown() {
        return false;
    }

    private void registerBridgeReceiver() {
        if (bridgeReceiver != null) {
            return;
        }
        IntentFilter filter = new IntentFilter();
        filter.addAction(ACTION_PING);
        filter.addAction(ACTION_CLIPBOARD_GET);
        filter.addAction(ACTION_CLIPBOARD_SET);
        filter.addAction(ACTION_INPUT_TEXT);
        bridgeReceiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                if (intent == null || intent.getAction() == null) {
                    return;
                }
                String action = intent.getAction();
                if (ACTION_PING.equals(action)) {
                    setResultCode(Activity.RESULT_OK);
                    setResultData("pong");
                } else if (ACTION_CLIPBOARD_GET.equals(action)) {
                    String clip = readClipboardText();
                    String encoded = Base64.encodeToString(
                            clip.getBytes(StandardCharsets.UTF_8),
                            Base64.NO_WRAP
                    );
                    setResultCode(Activity.RESULT_OK);
                    setResultData(encoded);
                } else if (ACTION_CLIPBOARD_SET.equals(action)) {
                    String text = decodeBase64(intent.getStringExtra(EXTRA_B64));
                    boolean ok = writeClipboardText(text);
                    setResultCode(ok ? Activity.RESULT_OK : Activity.RESULT_CANCELED);
                    setResultData(ok ? "ok" : "error");
                } else if (ACTION_INPUT_TEXT.equals(action)) {
                    String text = decodeBase64(intent.getStringExtra(EXTRA_B64));
                    String outcome = commitOrCopy(text);
                    setResultCode(Activity.RESULT_OK);
                    setResultData(outcome);
                }
            }
        };
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(bridgeReceiver, filter, SHELL_PERMISSION, null, Context.RECEIVER_EXPORTED);
        } else {
            registerReceiver(bridgeReceiver, filter, SHELL_PERMISSION, null);
        }
    }

    private void unregisterBridgeReceiver() {
        if (bridgeReceiver != null) {
            try {
                unregisterReceiver(bridgeReceiver);
            } catch (Exception ignored) {
            }
            bridgeReceiver = null;
        }
    }

    private static String decodeBase64(String raw) {
        if (TextUtils.isEmpty(raw)) {
            return "";
        }
        try {
            byte[] decoded = Base64.decode(raw.trim(), Base64.DEFAULT);
            return new String(decoded, StandardCharsets.UTF_8);
        } catch (Exception ignored) {
            return "";
        }
    }

    private String readClipboardText() {
        try {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm == null) {
                return "";
            }
            ClipData clip = cm.getPrimaryClip();
            if (clip == null || clip.getItemCount() == 0) {
                return "";
            }
            CharSequence seq = clip.getItemAt(0).coerceToText(this);
            return seq == null ? "" : seq.toString();
        } catch (Exception ignored) {
            return "";
        }
    }

    private boolean writeClipboardText(String text) {
        try {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm == null) {
                return false;
            }
            cm.setPrimaryClip(ClipData.newPlainText("aion_bridge", text == null ? "" : text));
            return true;
        } catch (Exception ignored) {
            return false;
        }
    }

    private String commitOrCopy(String text) {
        if (text == null) {
            text = "";
        }
        InputConnection ic = getCurrentInputConnection();
        if (ic != null) {
            try {
                if (ic.commitText(text, 1)) {
                    return "committed";
                }
            } catch (Exception ignored) {
            }
        }
        writeClipboardText(text);
        return "clipboard_fallback";
    }
}
