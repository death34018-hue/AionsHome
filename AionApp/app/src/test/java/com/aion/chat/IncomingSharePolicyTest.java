package com.aion.chat;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

public class IncomingSharePolicyTest {
    @Test
    public void extractsPlainTextAndMergesUniqueSubject() {
        String extracted = IncomingSharePolicy.extractSharedText(
                "android.intent.action.SEND",
                "text/plain",
                "http://xhslink.com/o/abc123 复制后打开【小红书】查看笔记！",
                "超有趣的帖子");
        assertEquals(
                "超有趣的帖子\nhttp://xhslink.com/o/abc123 复制后打开【小红书】查看笔记！",
                extracted);

        String duplicateSubject = IncomingSharePolicy.extractSharedText(
                "android.intent.action.SEND",
                "text/plain",
                "超有趣的帖子 http://xhslink.com/o/abc123",
                "超有趣的帖子");
        assertEquals("超有趣的帖子 http://xhslink.com/o/abc123", duplicateSubject);
    }

    @Test
    public void rejectsUnsupportedActionMimeOrBlankText() {
        assertNull(IncomingSharePolicy.extractSharedText(
                "android.intent.action.VIEW", "text/plain", "http://xhslink.com/o/abc", null));
        assertNull(IncomingSharePolicy.extractSharedText(
                "android.intent.action.SEND", "image/png", "http://xhslink.com/o/abc", null));
        assertNull(IncomingSharePolicy.extractSharedText(
                "android.intent.action.SEND", "text/plain", "   \n  ", ""));
    }

    @Test
    public void capsLengthAndSafelyQuotesJsInvocation() {
        StringBuilder longText = new StringBuilder();
        for (int i = 0; i < 2500; i++) {
            longText.append('a');
        }
        String capped = IncomingSharePolicy.extractSharedText(
                "android.intent.action.SEND", "text/plain", longText.toString(), null);
        assertEquals(2000, capped.length());

        String js = IncomingSharePolicy.buildDeliverJs("标题 \"测试\"\n</script>\\end");
        assertTrue(js.startsWith("window.handleAionIncomingShare?.("));
        assertTrue(js.endsWith(") === true"));
        assertFalse(js.contains("</script>"));
        assertTrue(js.contains("\\u003c/script>"));
        assertTrue(js.contains("\\n"));
        assertTrue(js.contains("\\\"测试\\\""));
    }
}
