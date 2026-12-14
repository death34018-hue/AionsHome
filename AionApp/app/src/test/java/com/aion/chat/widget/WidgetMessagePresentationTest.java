package com.aion.chat.widget;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class WidgetMessagePresentationTest {
    @Test
    public void emptyOrBlankContentShowsOnlyEmptyHint() {
        for (String content : new String[]{null, "", "   \n "}) {
            WidgetMessagePresentation view = WidgetMessagePresentation.from("Aion", content);
            assertTrue(view.emptyHintVisible);
            assertFalse(view.cardVisible);
            assertFalse(view.speakerVisible);
            assertEquals("", view.speakerText);
            assertEquals("", view.contentText);
        }
    }

    @Test
    public void contentWithSpeakerShowsCardAndTrimmedSpeaker() {
        WidgetMessagePresentation view = WidgetMessagePresentation.from("  Aion  ", "  早点休息，别熬太晚  ");

        assertFalse(view.emptyHintVisible);
        assertTrue(view.cardVisible);
        assertTrue(view.speakerVisible);
        assertEquals("Aion", view.speakerText);
        assertEquals("早点休息，别熬太晚", view.contentText);
    }

    @Test
    public void contentWithoutSpeakerHidesSpeakerLine() {
        WidgetMessagePresentation view = WidgetMessagePresentation.from("  ", "记得喝水");

        assertFalse(view.emptyHintVisible);
        assertTrue(view.cardVisible);
        assertFalse(view.speakerVisible);
        assertEquals("", view.speakerText);
        assertEquals("记得喝水", view.contentText);
    }
}
