package com.aion.chat.widget;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;

final class WidgetRefreshScheduler {
    private WidgetRefreshScheduler() {}

    static void scheduleNext(Context context) {
        long bannerExpiry = WidgetBannerState.activeExpiry(context, System.currentTimeMillis());
        if (bannerExpiry <= 0L) {
            cancel(context);
            return;
        }
        AlarmManager alarms = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (alarms == null) return;
        alarms.setAndAllowWhileIdle(AlarmManager.RTC, bannerExpiry, pendingIntent(context));
    }

    static void cancel(Context context) {
        AlarmManager alarms = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (alarms != null) alarms.cancel(pendingIntent(context));
    }

    private static PendingIntent pendingIntent(Context context) {
        Intent intent = new Intent(context, CompanionWidgetProvider.class)
                .setAction(CompanionWidgetProvider.ACTION_THEME_REFRESH);
        return PendingIntent.getBroadcast(context, 41, intent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }
}
