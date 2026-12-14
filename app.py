import json
import os
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, url_for
from werkzeug.exceptions import BadRequest, UnsupportedMediaType


app = Flask(__name__)

# Keep the data file beside this Python file so the app works from any directory.
app.config["COURSES_FILE"] = Path(__file__).with_name("courses.json")

VALID_STATUSES = {"Not Started", "In Progress", "Completed"}
REQUIRED_FIELDS = ("name", "description", "target_date", "status")
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class CourseFileError(Exception):
    """Raised when the course file cannot be read or contains invalid data."""


def load_courses():
    """Load courses from JSON, creating the file with an empty list if needed."""
    courses_file = Path(app.config["COURSES_FILE"])

    try:
        with courses_file.open("r", encoding="utf-8") as file:
            courses = json.load(file)
    except FileNotFoundError:
        # Creating the file on first access means a fresh checkout can run immediately.
        save_courses([])
        return []
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise CourseFileError("Could not read the courses file.") from error

    if not isinstance(courses, list):
        raise CourseFileError("The courses file must contain a JSON array.")

    seen_ids = set()
    for course in courses:
        if not isinstance(course, dict):
            raise CourseFileError("The courses file contains invalid course data.")
        course_id = course.get("id")
        if (
            type(course_id) is not int
            or course_id < 1
            or course_id in seen_ids
            or not isinstance(course.get("created_at"), str)
        ):
            raise CourseFileError("The courses file contains invalid course data.")
        validated, error = validate_course(course)
        if error or validated is None:
            raise CourseFileError("The courses file contains invalid course data.")
        seen_ids.add(course_id)

    return courses


def save_courses(courses):
    """Atomically replace the JSON file with all courses."""
    courses_file = Path(app.config["COURSES_FILE"])
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=courses_file.parent,
            prefix=f".{courses_file.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            json.dump(courses, file, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_path, courses_file)
        temporary_path = None
    except OSError as error:
        raise CourseFileError("Could not write the courses file.") from error
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                pass


def request_json_object():
    """Parse a JSON request body and return a JSON error response on failure."""
    try:
        data = request.get_json()
    except UnsupportedMediaType:
        return None, (jsonify({"error": "Content-Type must be application/json."}), 415)
    except BadRequest:
        return None, (jsonify({"error": "Request body must be valid JSON."}), 400)

    if not isinstance(data, dict):
        return None, (jsonify({"error": "Request body must be a JSON object."}), 400)
    return data, None


def validate_course(data):
    """Check that the request contains all valid, editable course fields."""
    if not isinstance(data, dict):
        return None, "Request body must be a JSON object."

    missing_fields = [field for field in REQUIRED_FIELDS if field not in data]
    if missing_fields:
        return None, "Missing required fields: " + ", ".join(missing_fields)

    if not all(isinstance(data[field], str) for field in REQUIRED_FIELDS):
        return None, "Course fields must all be strings."

    course = {field: data[field].strip() for field in REQUIRED_FIELDS}
    if any(not course[field] for field in REQUIRED_FIELDS):
        return None, "Course fields cannot be empty."

    target_date = course["target_date"]
    if not DATE_PATTERN.fullmatch(target_date):
        return None, "target_date must use YYYY-MM-DD format."
    try:
        date.fromisoformat(target_date)
    except ValueError:
        return None, "target_date must be a valid calendar date."

    if course["status"] not in VALID_STATUSES:
        return None, "status must be Not Started, In Progress, or Completed."

    return course, None


def find_course(courses, course_id):
    """Find a course by its integer ID, or return None if it does not exist."""
    return next((course for course in courses if course.get("id") == course_id), None)


def file_error_response(error):
    """Return a consistent server error when JSON storage is unavailable."""
    return jsonify({"error": str(error)}), 500


@app.get("/")
def dashboard():
    """Serve the dashboard from the same origin as the API."""
    return send_from_directory(app.root_path, "index.html")


@app.route("/api/courses", methods=["GET"], strict_slashes=False)
def list_courses():
    """Return every saved course."""
    try:
        return jsonify(load_courses())
    except CourseFileError as error:
        return file_error_response(error)


@app.get("/api/courses/stats")
def course_stats():
    """Return the total course count and counts grouped by status."""
    try:
        courses = load_courses()
    except CourseFileError as error:
        return file_error_response(error)

    status_counts = {status: 0 for status in sorted(VALID_STATUSES)}
    for course in courses:
        status = course.get("status")
        if status in status_counts:
            status_counts[status] += 1

    return jsonify({
        "total_courses": len(courses),
        "by_status": status_counts,
    })


@app.post("/api/courses")
def create_course():
    """Validate and save a new course with an integer ID and timestamp."""
    data, response = request_json_object()
    if response:
        return response
    course_data, error = validate_course(data)
    if error:
        return jsonify({"error": error}), 400

    try:
        courses = load_courses()
        # Use the next ID after the largest current ID; an empty file starts at 1.
        course_id = max((course.get("id", 0) for course in courses), default=0) + 1
        course = {
            "id": course_id,
            **course_data,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        courses.append(course)
        save_courses(courses)
    except CourseFileError as error:
        return file_error_response(error)

    return (
        jsonify(course),
        201,
        {"Location": url_for("get_course", course_id=course_id)},
    )


@app.get("/api/courses/<int:course_id>")
def get_course(course_id):
    """Return one course, or a 404 response if the ID is unknown."""
    try:
        course = find_course(load_courses(), course_id)
    except CourseFileError as error:
        return file_error_response(error)

    if course is None:
        return jsonify({"error": "Course not found."}), 404
    return jsonify(course)


@app.put("/api/courses/<int:course_id>")
def update_course(course_id):
    """Replace editable fields while keeping the original ID and timestamp."""
    data, response = request_json_object()
    if response:
        return response
    course_data, error = validate_course(data)
    if error:
        return jsonify({"error": error}), 400

    try:
        courses = load_courses()
        course = find_course(courses, course_id)
        if course is None:
            return jsonify({"error": "Course not found."}), 404

        course.update(course_data)
        save_courses(courses)
    except CourseFileError as error:
        return file_error_response(error)

    return jsonify(course)


@app.delete("/api/courses/<int:course_id>")
def delete_course(course_id):
    """Delete one course and return an empty 204 response."""
    try:
        courses = load_courses()
        course = find_course(courses, course_id)
        if course is None:
            return jsonify({"error": "Course not found."}), 404

        courses.remove(course)
        save_courses(courses)
    except CourseFileError as error:
        return file_error_response(error)

    return "", 204


if __name__ == "__main__":
    # Debug mode is convenient locally; turn it off when deploying publicly.
    courses_file = Path(app.config["COURSES_FILE"]).resolve()
    print("CodeCraftHub API is starting...")
    print(f"Data will be stored in: {courses_file}")
    print("API will be available at: http://localhost:5000")
    app.run(debug=True, use_reloader=False)
