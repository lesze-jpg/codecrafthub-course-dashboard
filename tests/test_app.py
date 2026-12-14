import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import CourseFileError, app


class CourseApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        app.config["TESTING"] = True
        app.config["COURSES_FILE"] = Path(self.temp_dir.name) / "courses.json"
        self.client = app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def course_payload(self):
        return {
            "name": "REST API Fundamentals",
            "description": "Learn HTTP and API design",
            "target_date": "2027-01-31",
            "status": "Not Started",
        }

    def test_dashboard_is_served_from_the_api_origin(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.content_type)
        self.assertIn(
            b"<title>CodeCraftHub: Your Learning Management Platform</title>",
            response.data,
        )
        response.close()

    def test_create_course_persists_and_can_be_retrieved(self):
        response = self.client.post("/api/courses", json=self.course_payload())

        self.assertEqual(response.status_code, 201)
        course = response.get_json()
        self.assertEqual(course["id"], 1)
        self.assertTrue(course["created_at"])
        self.assertEqual(json.loads(app.config["COURSES_FILE"].read_text())[0], course)
        self.assertEqual(self.client.get("/api/courses/1").get_json(), course)

    def test_invalid_date_is_rejected(self):
        payload = self.course_payload()
        payload["target_date"] = "31-01-2027"

        response = self.client.post("/api/courses", json=payload)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(app.config["COURSES_FILE"].exists())

    def test_impossible_date_and_non_ascii_digits_are_rejected(self):
        for target_date in ("2027-02-29", "２０２７-01-31"):
            with self.subTest(target_date=target_date):
                payload = self.course_payload()
                payload["target_date"] = target_date

                response = self.client.post("/api/courses", json=payload)

                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())

    def test_missing_fields_and_invalid_status_are_rejected(self):
        missing_field = self.course_payload()
        del missing_field["description"]
        missing_response = self.client.post("/api/courses", json=missing_field)

        invalid_status = self.course_payload()
        invalid_status["status"] = "Paused"
        status_response = self.client.post("/api/courses", json=invalid_status)

        self.assertEqual(missing_response.status_code, 400)
        self.assertIn("description", missing_response.get_json()["error"])
        self.assertEqual(status_response.status_code, 400)
        self.assertIn("status", status_response.get_json()["error"])

    def test_non_object_and_invalid_json_bodies_return_json_errors(self):
        responses = (
            self.client.post("/api/courses", json=["not", "an", "object"]),
            self.client.post("/api/courses", json=None),
            self.client.post(
                "/api/courses",
                data='{"name":',
                content_type="application/json",
            ),
            self.client.post("/api/courses", data='{"name":"course"}'),
        )

        for response in responses:
            with self.subTest(status=response.status_code):
                self.assertIn(response.status_code, (400, 415))
                self.assertIn("error", response.get_json())

    def test_update_requires_json_object_and_required_fields(self):
        created = self.client.post("/api/courses", json=self.course_payload())

        response = self.client.put(
            f"/api/courses/{created.get_json()['id']}",
            json={"name": "Incomplete"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("description", response.get_json()["error"])

    def test_file_is_created_when_listing_courses(self):
        response = self.client.get("/api/courses")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), [])
        self.assertEqual(app.config["COURSES_FILE"].read_text().strip(), "[]")

    def test_stats_returns_zero_counts_when_there_are_no_courses(self):
        response = self.client.get("/api/courses/stats")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "total_courses": 0,
                "by_status": {
                    "Completed": 0,
                    "In Progress": 0,
                    "Not Started": 0,
                },
            },
        )

    def test_stats_counts_courses_by_status(self):
        for status in ("Not Started", "In Progress", "In Progress", "Completed"):
            payload = self.course_payload()
            payload["status"] = status
            self.client.post("/api/courses", json=payload)

        response = self.client.get("/api/courses/stats")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "total_courses": 4,
                "by_status": {
                    "Completed": 1,
                    "In Progress": 2,
                    "Not Started": 1,
                },
            },
        )

    def test_file_errors_return_server_error(self):
        app.config["COURSES_FILE"] = Path(self.temp_dir.name)

        response = self.client.get("/api/courses")

        self.assertEqual(response.status_code, 500)
        self.assertIn("error", response.get_json())

    def test_invalid_json_file_returns_server_error(self):
        app.config["COURSES_FILE"].write_text("{invalid", encoding="utf-8")

        response = self.client.get("/api/courses")

        self.assertEqual(response.status_code, 500)
        self.assertIn("error", response.get_json())

    def test_write_errors_return_server_error(self):
        with patch("app.save_courses", side_effect=CourseFileError(
            "Could not write the courses file."
        )):
            response = self.client.post("/api/courses", json=self.course_payload())

        self.assertEqual(response.status_code, 500)
        self.assertIn("write", response.get_json()["error"])

    def test_atomic_write_failure_preserves_existing_file(self):
        self.client.get("/api/courses")

        with patch("app.os.replace", side_effect=OSError("replace failed")):
            response = self.client.post("/api/courses", json=self.course_payload())

        self.assertEqual(response.status_code, 500)
        self.assertEqual(json.loads(app.config["COURSES_FILE"].read_text()), [])
        self.assertEqual(list(Path(self.temp_dir.name).glob("*.tmp")), [])

    def test_update_and_delete_course(self):
        created = self.client.post("/api/courses", json=self.course_payload())
        course = created.get_json()
        updated_payload = self.course_payload()
        updated_payload["status"] = "In Progress"

        updated = self.client.put("/api/courses/1", json=updated_payload)
        deleted = self.client.delete("/api/courses/1")

        self.assertEqual(updated.get_json()["status"], "In Progress")
        self.assertEqual(updated.get_json()["id"], course["id"])
        self.assertEqual(updated.get_json()["created_at"], course["created_at"])
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(self.client.get("/api/courses").get_json(), [])

    def test_missing_courses_return_json_not_found(self):
        responses = (
            self.client.get("/api/courses/99"),
            self.client.put("/api/courses/99", json=self.course_payload()),
            self.client.delete("/api/courses/99"),
        )

        for response in responses:
            with self.subTest(status=response.status_code):
                self.assertEqual(response.status_code, 404)
                self.assertIn("error", response.get_json())

    def test_course_ids_increase_and_are_not_reused_after_delete(self):
        first = self.client.post("/api/courses", json=self.course_payload())
        second = self.client.post("/api/courses", json=self.course_payload())
        self.client.delete(f"/api/courses/{first.get_json()['id']}")
        third = self.client.post("/api/courses", json=self.course_payload())

        self.assertEqual(first.get_json()["id"], 1)
        self.assertEqual(second.get_json()["id"], 2)
        self.assertEqual(third.get_json()["id"], 3)
        self.assertEqual(second.headers["Location"], "/api/courses/2")


if __name__ == "__main__":
    unittest.main()
