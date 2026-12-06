package com.aion.chat;

import org.junit.Test;

import java.io.File;
import java.nio.file.Files;
import java.util.Arrays;

import okhttp3.OkHttpClient;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

public class MediaCacheImageTest {

    private static void deleteTree(File dir) {
        File[] files = dir.listFiles();
        if (files != null) {
            for (File f : files) f.delete();
        }
        dir.delete();
    }

    @Test
    public void thumbnailEndpointIsCacheableAndPathTraversalIsRejected() {
        assertTrue(MediaCacheStore.isCacheablePath("/uploads/photo.jpg"));
        assertTrue(MediaCacheStore.isCacheablePath("/cr-uploads/2026-12-06/pic.jpg"));
        assertTrue(MediaCacheStore.isCacheablePath("/api/chat-media/thumbnail"));
        assertFalse(MediaCacheStore.isCacheablePath("/api/conversations"));

        assertEquals("/api/chat-media/thumbnail?src=%2Fuploads%2Fa.jpg",
                MediaCacheStore.normalizeCacheKeyInput("/api/chat-media/thumbnail?src=%2Fuploads%2Fa.jpg"));
        assertNull(MediaCacheStore.normalizeCacheKeyInput("/uploads/../secret.jpg"));
        assertNull(MediaCacheStore.normalizeCacheKeyInput("/etc/passwd"));
    }

    @Test
    public void putStoresUploadedImageImmediatelyForOfflineRead() throws Exception {
        File dir = Files.createTempDirectory("aion-img-put").toFile();
        MediaCacheStore cache = new MediaCacheStore(dir, null, new OkHttpClient());
        try {
            byte[] payload = new byte[]{1, 2, 3, 4, 5, 6, 7, 8};
            assertTrue(cache.put("/uploads/just-sent.jpg", "image/jpeg", payload));
            File cached = cache.lookupCachedData("/uploads/just-sent.jpg");
            assertNotNull("uploaded image should hit disk cache immediately", cached);
            assertArrayEquals(payload, Files.readAllBytes(cached.toPath()));
        } finally {
            cache.shutdown();
            deleteTree(dir);
        }
    }

    @Test
    public void expiredEntriesAreAutomaticallyDeletedEvenBelowSizeLimit() throws Exception {
        File dir = Files.createTempDirectory("aion-img-ttl").toFile();
        MediaCacheStore cache = new MediaCacheStore(dir, null, new OkHttpClient());
        try {
            cache.setLimitMb(512);
            cache.setMaxAgeDays(7);

            byte[] staleBytes = new byte[]{10, 20, 30};
            byte[] freshBytes = new byte[]{40, 50, 60};
            assertTrue(cache.put("/uploads/old-photo.jpg", "image/jpeg", staleBytes));
            assertTrue(cache.put("/uploads/recent-photo.jpg", "image/jpeg", freshBytes));

            File staleFile = cache.lookupCachedData("/uploads/old-photo.jpg");
            assertNotNull(staleFile);
            long tenDaysAgo = System.currentTimeMillis() - 10L * 24L * 60L * 60L * 1000L;
            assertTrue(staleFile.setLastModified(tenDaysAgo));

            cache.enforceLimitNow();

            assertNull("expired image must be removed automatically",
                    cache.lookupCachedData("/uploads/old-photo.jpg"));
            assertNotNull("recent image must remain cached",
                    cache.lookupCachedData("/uploads/recent-photo.jpg"));
            assertEquals(1, cache.getInfo().getInt("files"));
        } finally {
            cache.shutdown();
            deleteTree(dir);
        }
    }

    @Test
    public void expiredThumbnailAndUploadEntriesAreCleanedUpWithoutRemovingFreshFiles() throws Exception {
        File dir = Files.createTempDirectory("aion-img-thumb").toFile();
        MediaCacheStore cache = new MediaCacheStore(dir, null, new OkHttpClient());
        try {
            byte[] thumbBytes = new byte[]{1, 2, 3, 4};
            assertTrue(cache.put("/api/chat-media/thumbnail?src=%2Fuploads%2Fpic.jpg", "image/webp", thumbBytes));
            File cachedThumb = cache.lookupCachedData("/api/chat-media/thumbnail?src=%2Fuploads%2Fpic.jpg");
            assertNotNull(cachedThumb);
            assertArrayEquals(thumbBytes, Files.readAllBytes(cachedThumb.toPath()));

            // Verify defaults reflect tighter 512 MB cap and 14-day retention.
            assertEquals(512, cache.getInfo().getInt("limitMb"));
            assertEquals(14, cache.getInfo().getInt("maxAgeDays"));
            assertEquals(1, cache.getInfo().getInt("files"));

            cache.setMaxAgeDays(1);
            long twoDaysAgo = System.currentTimeMillis() - 2L * 24L * 60L * 60L * 1000L;
            assertTrue(cachedThumb.setLastModified(twoDaysAgo));
            assertNull("lookupCachedData must not serve expired thumbnail",
                    cache.lookupCachedData("/api/chat-media/thumbnail?src=%2Fuploads%2Fpic.jpg"));
            cache.enforceLimitNow();
            assertEquals(0, cache.getInfo().getInt("files"));
        } finally {
            cache.shutdown();
            deleteTree(dir);
        }
    }
}
