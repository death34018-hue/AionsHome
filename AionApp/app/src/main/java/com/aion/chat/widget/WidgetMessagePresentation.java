package com.aion.chat.widget;

final class WidgetMessagePresentation {
    final boolean emptyHintVisible;
    final boolean cardVisible;
    final boolean speakerVisible;
    final String speakerText;
    final String contentText;

    private WidgetMessagePresentation(boolean emptyHintVisible,
                                      boolean cardVisible,
                                      boolean speakerVisible,
                                      String speakerText,
                                      String contentText) {
        this.emptyHintVisible = emptyHintVisible;
        this.cardVisible = cardVisible;
        this.speakerVisible = speakerVisible;
        this.speakerText = speakerText;
        this.contentText = contentText;
    }

    static WidgetMessagePresentation from(String actorName, String content) {
        String cleanContent = content == null ? "" : content.trim();
        if (cleanContent.isEmpty()) {
            return new WidgetMessagePresentation(true, false, false, "", "");
        }
        String cleanSpeaker = actorName == null ? "" : actorName.trim();
        return new WidgetMessagePresentation(
                false,
                true,
                !cleanSpeaker.isEmpty(),
                cleanSpeaker,
                cleanContent
        );
    }
}
