import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from album import AlbumStore
from routes import album as album_routes


def sample_image():
    output = io.BytesIO()
    Image.new("RGB", (12, 8), "teal").save(output, "PNG")
    return output.getvalue()


class AlbumTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = AlbumStore(Path(self.temp.name))

    def test_generated_photo_preserves_prompt_original_and_reference(self):
        original = sample_image()
        photo = self.store.save_photo(original, source="generated", prompt="exact prompt\n第二行",
                                      model="image-model", actor="aion", reference_bytes=original)
        self.assertEqual(photo["prompt"], "exact prompt\n第二行")
        self.assertEqual(photo["model"], "image-model")
        self.assertEqual((self.store.images_dir / photo["filename"]).read_bytes(), original)
        self.assertTrue((self.store.references_dir / photo["reference_filename"]).is_file())
        self.assertEqual((photo["width"], photo["height"]), (12, 8))
        self.assertTrue(photo["url"].startswith("/uploads/album/"))

    def test_remove_photo_deletes_record_views_files_and_only_unreferenced_reference(self):
        ref_bytes = b"shared-reference-image-bytes"
        kept = self.store.save_photo(sample_image(), source="generated", actor="aion", reference_bytes=ref_bytes)
        gone = self.store.save_photo(sample_image(), source="generated", actor="aion", reference_bytes=ref_bytes)
        solo_ref = b"solo-reference-image-bytes"
        solo = self.store.save_photo(sample_image(), source="generated", actor="aion", reference_bytes=solo_ref)
        self.store.move_photos([kept["id"], gone["id"], solo["id"]], "family")
        self.store.mark_viewed("aion", [kept["id"], gone["id"], solo["id"]])

        self.assertTrue(self.store.remove_photo(gone["id"]))
        self.assertFalse(self.store.remove_photo(gone["id"]))
        reopened = AlbumStore(Path(self.temp.name))
        self.assertIsNone(reopened.get_photo(gone["id"]))
        self.assertEqual(reopened.get_photo_views(gone["id"]), [])
        self.assertFalse((reopened.images_dir / gone["filename"]).exists())
        self.assertFalse((reopened.thumbnails_dir / (gone["id"] + ".webp")).exists())
        self.assertTrue((reopened.references_dir / kept["reference_filename"]).is_file())
        self.assertTrue((reopened.images_dir / kept["filename"]).is_file())

        self.assertTrue(reopened.remove_photo(solo["id"]))
        self.assertFalse((reopened.references_dir / solo["reference_filename"]).exists())

    def test_delete_photos_batch_deletes_selected_dedups_skips_missing_and_cleans_missing_original(self):
        kept = self.store.save_photo(sample_image(), source="upload", original_name="keep.png")
        first = self.store.save_photo(sample_image(), source="upload", original_name="one.png")
        second = self.store.save_photo(sample_image(), source="generated", actor="connor")
        (self.store.images_dir / second["filename"]).unlink()
        expected_freed = (
            (self.store.images_dir / first["filename"]).stat().st_size
            + (self.store.thumbnails_dir / (first["id"] + ".webp")).stat().st_size
            + (self.store.thumbnails_dir / (second["id"] + ".webp")).stat().st_size
        )

        result = self.store.delete_photos([first["id"], second["id"], first["id"], "missing-id"])
        self.assertEqual(result["deleted_ids"], [first["id"], second["id"]])
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["freed_bytes"], expected_freed)
        self.assertFalse((self.store.images_dir / first["filename"]).exists())
        self.assertFalse((self.store.thumbnails_dir / (first["id"] + ".webp")).exists())
        self.assertFalse((self.store.thumbnails_dir / (second["id"] + ".webp")).exists())
        self.assertIsNone(self.store.get_photo(first["id"]))
        self.assertIsNone(self.store.get_photo(second["id"]))
        self.assertEqual(self.store.list_photos()["total"], 1)
        self.assertTrue((self.store.images_dir / kept["filename"]).is_file())

    def test_purge_photo_file_deletes_record_image_and_thumbnail_only_for_that_photo(self):
        kept = self.store.save_photo(sample_image(), source="generated", actor="aion", kind="gift")
        gone = self.store.save_photo(sample_image(), source="generated", actor="aion", kind="gift")
        self.assertGreater(self.store.purge_photo_file(gone["filename"]), 0)
        self.assertFalse((self.store.images_dir / gone["filename"]).exists())
        self.assertFalse((self.store.thumbnails_dir / (gone["id"] + ".webp")).exists())
        self.assertIsNone(self.store.get_photo(gone["id"]))
        self.assertTrue((self.store.images_dir / kept["filename"]).is_file())
        self.assertEqual(self.store.purge_photo_file("../" + kept["filename"]), 0)
        self.assertEqual(self.store.purge_photo_file("missing.png"), 0)

    def test_date_edit_preserves_upload_time_and_invalid_image_is_not_saved(self):
        photo = self.store.save_photo(sample_image(), source="upload", taken_on="2020-01-02")
        updated = self.store.update_photo(photo["id"], taken_on="2021-03-04", title="旅行")
        self.assertEqual(updated["taken_on"], "2021-03-04")
        self.assertEqual(updated["created_at"], photo["created_at"])
        self.assertEqual(updated["prompt"], "")
        with self.assertRaises(ValueError):
            self.store.save_photo(b"<html>not a photo</html>", source="upload")
        self.assertEqual(self.store.list_photos()["total"], 1)

    def test_album_defaults_and_reclassification_do_not_move_or_change_files(self):
        original = sample_image()
        upload = self.store.save_photo(original, source="upload")
        generated = self.store.save_photo(original, source="generated", actor="connor", prompt="keep this")
        self.assertEqual(upload.get("album_id"), "family")
        self.assertEqual(generated.get("album_id"), "connor")
        updated = self.store.update_photo(generated["id"], album_id="family")
        self.assertEqual(updated["url"], generated["url"])
        self.assertEqual(updated["prompt"], "keep this")
        self.assertEqual((self.store.images_dir / generated["filename"]).read_bytes(), original)
        self.assertEqual(self.store.list_photos(album_id="family")["total"], 2)
        with self.assertRaises(ValueError):
            self.store.update_photo(upload["id"], album_id="unknown")

    def test_batch_move_changes_only_selected_categories_and_preserves_view_history(self):
        original = sample_image()
        photos = [self.store.save_photo(original, source="generated", album_id="family",
                                       prompt="keep prompt", taken_on="2020-01-02") for _ in range(3)]
        self.store.mark_viewed("aion", [photos[0]["id"]])
        selected = [p["id"] for p in photos[:2]]
        self.assertTrue(callable(getattr(self.store, "move_photos", None)), "batch move is missing")
        self.assertEqual(self.store.move_photos(selected + selected[:1], "connor"), 2)
        for photo in photos[:2]:
            self.assertEqual(self.store.get_photo(photo["id"]), {**photo, "album_id": "connor"})
            self.assertEqual((self.store.images_dir / photo["filename"]).read_bytes(), original)
        self.assertEqual(self.store.get_photo(photos[2]["id"])["album_id"], "family")
        self.store.move_photos(selected, "family")
        self.assertNotIn(photos[0]["id"], {p["id"] for p in self.store.random_unseen_photos("aion")})

    def test_batch_move_skips_removed_records_and_rejects_unknown_album(self):
        photo = self.store.save_photo(sample_image(), source="upload")
        removed = self.store.save_photo(sample_image(), source="upload")
        self.store.remove_photo(removed["id"])
        self.assertTrue(callable(getattr(self.store, "move_photos", None)), "batch move is missing")
        with self.assertRaises(ValueError):
            self.store.move_photos([photo["id"]], "unknown")
        self.assertEqual(self.store.get_photo(photo["id"])["album_id"], "family")
        self.assertEqual(self.store.move_photos([photo["id"], removed["id"], "missing"], "aion"), 1)
        self.assertIsNone(self.store.get_photo(removed["id"]))

    def test_view_history_reports_each_actor_without_marking_new_views(self):
        photo = self.store.save_photo(sample_image(), source="upload")
        self.assertTrue(callable(getattr(self.store, "get_photo_views", None)))
        self.assertEqual(self.store.get_photo_views(photo["id"]), [])
        self.store.mark_viewed("connor", [photo["id"]])
        views = self.store.get_photo_views(photo["id"])
        self.assertEqual([v["actor"] for v in views], ["connor"])
        self.assertGreater(views[0]["viewed_at"], 0)
        self.assertTrue(self.store.has_unseen_photos("aion"))
        self.store.mark_viewed("aion", [photo["id"]])
        self.assertEqual({v["actor"] for v in self.store.get_photo_views(photo["id"])}, {"aion", "connor"})

    def test_unseen_selection_is_family_only_and_independent_for_each_actor(self):
        self.assertTrue(hasattr(self.store, "random_unseen_photos"))
        family = [self.store.save_photo(sample_image(), source="upload") for _ in range(3)]
        self.store.save_photo(sample_image(), source="generated", actor="aion")
        removed = self.store.save_photo(sample_image(), source="upload")
        self.store.remove_photo(removed["id"])
        first = self.store.random_unseen_photos("aion")
        self.assertEqual(len(first), 2)
        self.assertTrue({p["id"] for p in first} <= {p["id"] for p in family})
        self.store.mark_viewed("aion", [p["id"] for p in first])
        reopened = AlbumStore(Path(self.temp.name))
        remaining = reopened.random_unseen_photos("aion")
        self.assertEqual(len(remaining), 1)
        self.assertNotIn(remaining[0]["id"], {p["id"] for p in first})
        self.assertEqual(len(reopened.random_unseen_photos("connor")), 2)
        reopened.mark_viewed("aion", [remaining[0]["id"]])
        self.assertEqual(reopened.random_unseen_photos("aion"), [])

    def test_legacy_photos_are_classified_once_without_resetting_user_choices(self):
        photo = self.store.save_photo(sample_image(), source="generated", actor="connor")
        with self.store._connect() as db:
            if "album_id" in {r[1] for r in db.execute("PRAGMA table_info(photos)")}:
                db.execute("DROP INDEX IF EXISTS photos_album")
                db.execute("ALTER TABLE photos DROP COLUMN album_id")
        migrated = AlbumStore(Path(self.temp.name))
        self.assertEqual(migrated.get_photo(photo["id"]).get("album_id"), "connor")
        migrated.update_photo(photo["id"], album_id="family")
        self.assertEqual(AlbumStore(Path(self.temp.name)).get_photo(photo["id"])["album_id"], "family")


class AlbumRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = AlbumStore(Path(self.temp.name))
        app = FastAPI()
        app.include_router(album_routes.router)
        self.client = TestClient(app)

    def test_delete_single_photo_route_deletes_files_and_returns_404_when_missing(self):
        photo = self.store.save_photo(sample_image(), source="upload", original_name="single.png")
        expected_freed = (
            (self.store.images_dir / photo["filename"]).stat().st_size
            + (self.store.thumbnails_dir / (photo["id"] + ".webp")).stat().st_size
        )
        with patch.object(album_routes, "get_album_store", return_value=self.store):
            resp = self.client.delete(f"/api/album/photos/{photo['id']}")
            again = self.client.delete(f"/api/album/photos/{photo['id']}")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {
            "ok": True,
            "deleted": 1,
            "freed_bytes": expected_freed,
            "files_deleted": True,
        })
        self.assertFalse((self.store.images_dir / photo["filename"]).exists())
        self.assertFalse((self.store.thumbnails_dir / (photo["id"] + ".webp")).exists())
        self.assertEqual(again.status_code, 404)

    def test_batch_delete_route_deletes_selected_photos_and_validates_payload(self):
        kept = self.store.save_photo(sample_image(), source="upload", original_name="kept.png")
        one = self.store.save_photo(sample_image(), source="upload", original_name="one.png")
        two = self.store.save_photo(sample_image(), source="generated", actor="aion")
        with patch.object(album_routes, "get_album_store", return_value=self.store):
            empty_resp = self.client.post("/api/album/photos/delete", json={"photo_ids": []})
            resp = self.client.post("/api/album/photos/delete", json={"photo_ids": [one["id"], two["id"], "missing"]})

        self.assertEqual(empty_resp.status_code, 422)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["deleted_ids"], [one["id"], two["id"]])
        self.assertEqual(body["deleted"], 2)
        self.assertEqual(body["skipped"], 1)
        self.assertGreater(body["freed_bytes"], 0)
        self.assertFalse((self.store.images_dir / one["filename"]).exists())
        self.assertFalse((self.store.images_dir / two["filename"]).exists())
        self.assertTrue((self.store.images_dir / kept["filename"]).is_file())


if __name__ == "__main__":
    unittest.main()
