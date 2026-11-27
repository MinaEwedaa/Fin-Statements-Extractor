import io
import os
import threading
import uuid
from flask import Flask, jsonify, render_template, request, send_file
from pipeline import parse_multi_sources, run_multi_pipeline

app = Flask(__name__)

# In-memory job store for multi-year / multi-company pipelines (avoids HTTP proxy timeouts)
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def _parse_years(years_str: str):
    if not years_str:
        return None
    try:
        if "-" in years_str:
            start_y, end_y = map(int, years_str.split("-"))
            return list(range(start_y, end_y + 1))
        return [int(years_str)]
    except Exception:
        return list(range(2018, 2026))


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/process", methods=["POST"])
def start_process():
    data = request.get_json(silent=True) or request.form
    raw_url = (data.get("url") or "").strip()
    sources = parse_multi_sources(raw_url)
    company = (data.get("company") or "").strip() or None
    member = (data.get("member") or "").strip()
    sector = (data.get("sector") or "").strip()
    years = _parse_years((data.get("years") or "").strip())

    if not sources:
        return jsonify({
            "ok": False,
            "error": "Please provide a valid IR URL, Mubasher link, or EGX ticker(s).",
        }), 400

    job_id = str(uuid.uuid4())
    with _jobs_lock:
        _jobs[job_id] = {
            "status": "running",
            "progress": f"Starting pipeline for {len(sources)} source(s)...",
            "error": None,
            "data": None,
            "filename": None,
        }

    def _worker():
        def on_progress(msg: str):
            with _jobs_lock:
                if job_id in _jobs:
                    _jobs[job_id]["progress"] = msg

        try:
            excel_stream, download_name = run_multi_pipeline(
                sources=sources,
                company=company,
                member=member,
                sector=sector,
                years=years,
                progress_cb=on_progress,
            )
            excel_stream.seek(0)
            with _jobs_lock:
                _jobs[job_id]["status"] = "done"
                _jobs[job_id]["progress"] = "Completed!"
                _jobs[job_id]["data"] = excel_stream.getvalue()
                _jobs[job_id]["filename"] = download_name
        except Exception as e:
            app.logger.exception("Error executing pipeline")
            with _jobs_lock:
                _jobs[job_id]["status"] = "error"
                _jobs[job_id]["error"] = str(e)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"ok": True, "job_id": job_id})


@app.route("/api/status/<job_id>", methods=["GET"])
def job_status(job_id: str):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return jsonify({"ok": False, "error": "Job not found."}), 404
        return jsonify({
            "ok": True,
            "status": job["status"],
            "progress": job["progress"],
            "error": job["error"],
            "filename": job["filename"],
        })


@app.route("/api/download/<job_id>", methods=["GET"])
def job_download(job_id: str):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job or job["status"] != "done" or not job["data"]:
            return jsonify({"ok": False, "error": "File not ready."}), 404
        data = job["data"]
        filename = job["filename"] or "Financial_Statements.xlsx"

    return send_file(
        io.BytesIO(data),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename,
    )


@app.route("/generate", methods=["POST"])
def generate_sync():
    data = request.get_json(silent=True) or request.form
    sources = parse_multi_sources((data.get("url") or "").strip())
    if not sources:
        return jsonify({"ok": False, "error": "Please provide a valid URL or ticker."}), 400
    try:
        excel_stream, download_name = run_multi_pipeline(
            sources=sources,
            company=(data.get("company") or "").strip() or None,
            member=(data.get("member") or "").strip(),
            sector=(data.get("sector") or "").strip(),
            years=_parse_years((data.get("years") or "").strip()),
        )
        excel_stream.seek(0)
        return send_file(
            excel_stream,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=download_name,
        )
    except Exception as e:
        app.logger.exception("Error executing pipeline")
        return jsonify({"ok": False, "error": f"Pipeline execution failed: {str(e)}"}), 500


@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Job or endpoint not found. If the server restarted, please run again."}), 404
    return err


@app.errorhandler(Exception)
def handle_exception(err):
    app.logger.exception("Unhandled error")
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": f"Server error: {str(err)}"}), 500
    return jsonify({"ok": False, "error": str(err)}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    print(f"[*] Starting server on http://127.0.0.1:{port}")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
