package com.aion.chat;

import java.util.Locale;

final class IncomingSharePolicy {
    private static final String ACTION_SEND = "android.intent.action.SEND";
    private static final int MAX_SHARED_LENGTH = 2000;

    private IncomingSharePolicy() {
    }

    static String extractSharedText(
            String action,
            String mimeType,
            String extraText,
            String extraSubject) {
        if (!ACTION_SEND.equals(action)) {
            return null;
        }
        if (mimeType != null && !mimeType.trim().isEmpty()) {
            String normalizedType = mimeType.trim().toLowerCase(Locale.ROOT);
            if (!normalizedType.startsWith("text/")) {
                return null;
            }
        }
        String text = extraText == null ? "" : extraText.trim();
        String subject = extraSubject == null ? "" : extraSubject.trim();
        String combined;
        if (!subject.isEmpty() && !text.contains(subject)) {
            combined = text.isEmpty() ? subject : (subject + "\n" + text);
        } else {
            combined = text;
        }
        combined = combined.trim();
        if (combined.isEmpty()) {
            return null;
        }
        if (combined.length() > MAX_SHARED_LENGTH) {
            combined = combined.substring(0, MAX_SHARED_LENGTH);
        }
        return combined;
    }

    static String buildDeliverJs(String sharedText) {
        return "window.handleAionIncomingShare?.(" + quoteJsString(sharedText) + ") === true";
    }

    private static String quoteJsString(String value) {
        String s = value == null ? "" : value;
        StringBuilder sb = new StringBuilder(s.length() + 8);
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char ch = s.charAt(i);
            switch (ch) {
                case '\\':
                    sb.append("\\\\");
                    break;
                case '"':
                    sb.append("\\\"");
                    break;
                case '\n':
                    sb.append("\\n");
                    break;
                case '\r':
                    sb.append("\\r");
                    break;
                case '\t':
                    sb.append("\\t");
                    break;
                case '<':
                    sb.append("\\u003c");
                    break;
                case '\u2028':
                    sb.append("\\u2028");
                    break;
                case '\u2029':
                    sb.append("\\u2029");
                    break;
                default:
                    if (ch < 0x20) {
                        sb.append(String.format(Locale.ROOT, "\\u%04x", (int) ch));
                    } else {
                        sb.append(ch);
                    }
                    break;
            }
        }
        sb.append('"');
        return sb.toString();
    }
}
