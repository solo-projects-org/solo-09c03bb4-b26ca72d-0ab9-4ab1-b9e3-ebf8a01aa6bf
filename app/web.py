"""Flask 路由：页面、上传合并、即时导出、快照制表、样例与 API。"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)

from .analysis import analyze_rows, checklist_dicts, collect_check_stations
from .csv_format import (
    CHECK_DETAILS_HEADER,
    CHECK_STATUS_HEADER,
    CHECKLIST_HEADERS,
    LEGACY_CHECKLIST_HEADERS,
    render_checklist,
)
from .db import get_db
from .importer import BatchRejected, import_csv_text, reset_all
from .reports import (
    get_report,
    list_reports,
    render_report,
    report_snapshot,
    start_report,
)
from .verifications import (
    VERIFY_MATCH,
    VERIFY_MISMATCH,
    delete_verification,
    load_verification_details,
    load_verifications,
    record_verification,
    record_verification_bulk,
)

bp = Blueprint("web", __name__)

# 允许通过网页一键载入的内置样例（白名单，防路径穿越）
SAMPLE_CHOICES = {
    "sample_basis.csv": "首批样例：5 张照片，覆盖独立证据链、共用原件、年份不相交、单依据、多引用",
    "sample_second_batch.csv": "第二批样例：对 ZP-004 做补录与同号替换，演示合并后清单变化",
    "bad_missing_ref.csv": "退回样例：引用了不存在的依据号（缺失引用）",
    "bad_cycle.csv": "退回样例：两条依据互相引用形成循环",
}


def _all_basis_rows(db):
    return [
        dict(row)
        for row in db.execute(
            """
            SELECT photo_no, basis_no, year_start, year_end, refs_json,
                   source_batch_id
            FROM basis ORDER BY photo_no, basis_no
            """
        )
    ]


def _csv_response(csv_text: str, filename: str) -> Response:
    # 加 UTF-8 BOM，方便 Excel 直接打开中文不乱码
    response = Response("\ufeff" + csv_text, mimetype="text/csv; charset=utf-8")
    response.headers["Content-Disposition"] = (
        f"attachment; filename=checklist.csv; filename*=UTF-8''{quote(filename)}"
    )
    return response


def _stamp() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _extract_csv_input() -> tuple[bytes | str | None, str | None]:
    """从 multipart 文件、表单文本、JSON 或原始请求体中取 CSV。"""
    upload = request.files.get("file")
    if upload is not None:
        return upload.read(), upload.filename or "上传.csv"

    pasted = request.form.get("csv_text")
    if pasted and pasted.strip():
        return pasted, request.form.get("filename") or "粘贴CSV.csv"

    if request.is_json:
        payload = request.get_json(silent=True) or {}
        csv_value = payload.get("csv") or payload.get("content")
        if csv_value:
            return str(csv_value), payload.get("filename") or "api-upload.csv"

    raw = request.get_data(as_text=True)
    if raw and raw.strip():
        return raw, "raw-upload.csv"
    return None, None


def _state_payload(db) -> dict:
    analysis = analyze_rows(_all_basis_rows(db), load_verifications(db))
    return {
        "totals": {
            "photo_count": analysis["photo_count"],
            "basis_count": analysis["basis_count"],
            "pair_count": analysis["pair_count"],
            "pending_count": analysis["pending_count"],
        },
        "checks": {
            "查齐": analysis["check_totals"]["查齐"],
            "需复查": analysis["check_totals"]["需复查"],
            "待查": analysis["check_totals"]["待查"],
        },
        "pairs": analysis["pairs"],
        "pending": analysis["pending"],
        "photos": analysis["photos"],
    }


# ---- 健康检查与首页 ---------------------------------------------------------

@bp.get("/healthz")
def healthz():
    db = get_db()
    try:
        db.execute("SELECT 1").fetchone()
        return jsonify(ok=True, service="photo-evidence-checker")
    except Exception as exc:  # pragma: no cover
        return jsonify(ok=False, error=str(exc)), 503


@bp.get("/")
def index():
    db = get_db()
    verification_details = load_verification_details(db)
    analysis = analyze_rows(_all_basis_rows(db), load_verifications(db))
    batches = db.execute(
        "SELECT * FROM batches ORDER BY id DESC LIMIT 12"
    ).fetchall()
    reports = list_reports(db, limit=6)
    return render_template(
        "index.html",
        a=analysis,
        batches=batches,
        reports=reports,
        sample_choices=SAMPLE_CHOICES,
        verification_details=verification_details,
    )


# ---- 上传合并（网页表单） ---------------------------------------------------

@bp.post("/upload")
def upload():
    db = get_db()
    csv_data, filename = _extract_csv_input()
    if csv_data is None:
        flash("未收到 CSV 文件或文本内容，请选择文件或粘贴 CSV 后再上传。", "error")
        return redirect(url_for("web.index"))
    try:
        summary = import_csv_text(db, csv_data, filename=filename or "上传.csv", kind="upload")
    except BatchRejected as rejected:
        flash(
            {
                "title": "整批退回：合并后校验未通过，原有依据全部保留、未作改动",
                "errors": rejected.errors,
            },
            "error",
        )
        return redirect(url_for("web.index"))
    flash(
        f"批次《{summary['filename']}》已合并：新增 {summary['inserted']} 条、"
        f"替换同号依据 {summary['replaced']} 条；"
        f"库内现有 {summary['photo_count']} 张照片、{summary['basis_count']} 条依据。",
        "success",
    )
    return redirect(url_for("web.index"))


# ---- JSON API ---------------------------------------------------------------

@bp.get("/api/state")
def api_state():
    return jsonify(_state_payload(get_db()))


@bp.post("/api/upload")
def api_upload():
    db = get_db()
    csv_data, filename = _extract_csv_input()
    if csv_data is None:
        return jsonify(ok=False, errors=["未收到 CSV 内容（multipart file / form csv_text / JSON csv / 原始体）"]), 400
    try:
        summary = import_csv_text(db, csv_data, filename=filename or "api-upload.csv", kind="api")
    except BatchRejected as rejected:
        return jsonify(ok=False, errors=rejected.errors), 400
    return jsonify(ok=True, summary=summary, state=_state_payload(db))


# ---- 即时导出（按当前库内依据） ---------------------------------------------

@bp.get("/export.csv")
def export_csv():
    from .analysis import build_checklist_csv

    csv_text, stats = build_checklist_csv(
        _all_basis_rows(get_db()), load_verifications(get_db())
    )
    filename = f"整册核查清单-即时-{_stamp()}.csv"
    current_app.logger.info("即时导出清单：%s", stats)
    return _csv_response(csv_text, filename)


# ---- 快照制表 ---------------------------------------------------------------

@bp.post("/tabulate")
def tabulate():
    db = get_db()
    report_id = start_report(db)
    report = get_report(db, report_id)
    if request.form.get("download") or request.args.get("download") == "1":
        csv_text, _analysis, _records = render_report(db, report)
        return _csv_response(
            csv_text, f"整册核查清单-制表{report_id}-{_stamp()}.csv"
        )
    flash(
        f"已开始制表（记录 #{report_id}）：已固定开始时刻各原件的入库批次与依据快照，"
        f"共 {report['pair_count']} 个依据对、"
        f"{report['pending_photo_count']} 张待补证照片。"
        f"查验签注可在清单预览中登记，按原件版本跨清单共用；制表期间仍可上传更正和签注。",
        "success",
    )
    return redirect(url_for("web.report_detail", report_id=report_id))


@bp.get("/reports")
def report_list():
    return render_template("reports.html", reports=list_reports(get_db()))


@bp.get("/reports/<int:report_id>")
def report_detail(report_id: int):
    db = get_db()
    report = get_report(db, report_id)
    if report is None:
        abort(404)
    csv_text, analysis, records = render_report(db, report)
    verification_details = load_verification_details(db)
    stations = collect_check_stations(analysis)
    has_unknown = any(st["version_unknown"] for st in stations)
    # 旧版清单（升级前快照）没有批次列，下载沿用旧列头，注明明细版本未知
    legacy = report_snapshot(report)
    headers = (
        LEGACY_CHECKLIST_HEADERS
        if legacy and all(row.get("source_batch_id") is None for row in legacy)
        else CHECKLIST_HEADERS
    )
    return render_template(
        "report_detail.html",
        report=report,
        records=records,
        headers=headers,
        analysis=analysis,
        stations=stations,
        has_unknown=has_unknown,
        verification_details=verification_details,
        verify_match=VERIFY_MATCH,
        verify_mismatch=VERIFY_MISMATCH,
        check_status_header=CHECK_STATUS_HEADER,
        check_details_header=CHECK_DETAILS_HEADER,
    )


@bp.get("/reports/<int:report_id>/download")
def report_download(report_id: int):
    db = get_db()
    report = get_report(db, report_id)
    if report is None:
        abort(404)
    # 清单构成来自快照；查验状态按当前签注实时标注（签注本身不属于快照）
    snapshot = report_snapshot(report)
    headers = (
        LEGACY_CHECKLIST_HEADERS
        if snapshot and all(row.get("source_batch_id") is None for row in snapshot)
        else CHECKLIST_HEADERS
    )
    records = checklist_dicts(analyze_rows(snapshot, load_verifications(db)))
    csv_text = render_checklist(records, headers)
    return _csv_response(
        csv_text, f"整册核查清单-制表{report_id}-{_stamp()}.csv"
    )


# ---- 原件查验签注 ---------------------------------------------------------


@bp.post("/verify")
def verify():
    db = get_db()
    next_url = request.form.get("next") or url_for("web.index")
    if not next_url.startswith("/") or next_url.startswith("//"):
        next_url = url_for("web.index")

    photo_no = (request.form.get("photo_no") or "").strip()
    original_no = (request.form.get("original_no") or "").strip()
    batch_raw = (request.form.get("source_batch_id") or "").strip()
    action = (request.form.get("action") or "").strip()
    result = (request.form.get("result") or "").strip()
    note = (request.form.get("note") or "").strip()

    try:
        source_batch_id = int(batch_raw) if batch_raw else None
    except ValueError:
        source_batch_id = None

    if not photo_no or not original_no or source_batch_id is None:
        flash(
            "该原件版本未知（旧清单缺少入库批次），只供查看，不能签注。",
            "error",
        )
        return redirect(next_url)

    # 只允许对库内仍为原件（无引用）且批次一致的行签注，避免签注落到不存在的版本上
    row = db.execute(
        """
        SELECT refs_json, source_batch_id FROM basis
        WHERE photo_no = ? AND basis_no = ?
        """,
        (photo_no, original_no),
    ).fetchone()
    if (
        row is None
        or json.loads(row["refs_json"] or "[]")
        or row["source_batch_id"] != source_batch_id
    ):
        flash(
            f"库内没有照片「{photo_no}」原件「{original_no}」的批次 {source_batch_id} 版本，"
            f"该签注未写入。请在对应的清单预览中登记。",
            "error",
        )
        return redirect(next_url)

    if action == "clear":
        delete_verification(
            db,
            photo_no=photo_no,
            original_no=original_no,
            source_batch_id=source_batch_id,
        )
        flash(
            f"已撤销照片「{photo_no}」原件「{original_no}」（批次 {source_batch_id}）的查验签注。",
            "success",
        )
        return redirect(next_url)

    if result not in (VERIFY_MATCH, VERIFY_MISMATCH):
        flash("查验结果只能选择“相符”或“不符”。", "error")
        return redirect(next_url)

    try:
        record_verification(
            db,
            photo_no=photo_no,
            original_no=original_no,
            source_batch_id=source_batch_id,
            result=result,
            note=note,
        )
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(next_url)

    label = "相符" if result == VERIFY_MATCH else "不符"
    flash(
        f"已登记查验签注：照片「{photo_no}」原件「{original_no}」（批次 {source_batch_id}）"
        f"记载年代与登记值{label}。同版原件在其它清单中共用此签注。",
        "success",
    )
    return redirect(next_url)


@bp.post("/reports/<int:report_id>/verify")
def report_verify(report_id: int):
    """在一份清单预览里逐原件登记/更正查验签注（表单一次提交多个原件）。"""
    db = get_db()
    report = get_report(db, report_id)
    if report is None:
        abort(404)

    analysis = analyze_rows(
        json.loads(report["snapshot_json"]), load_verifications(db)
    )
    # 只接受该清单快照里确实存在、且带入库批次的原件，防止前端伪造其它版本
    allowed = {
        (st["photo_no"], st["original_no"], int(st["source_batch_id"]))
        for st in collect_check_stations(analysis)
        if not st["version_unknown"] and st["source_batch_id"] is not None
    }

    entries: list[dict] = []
    for station_no in range(int(request.form.get("station_count") or 0)):
        photo_no = (request.form.get(f"photo_no_{station_no}") or "").strip()
        original_no = (request.form.get(f"original_no_{station_no}") or "").strip()
        batch_raw = (request.form.get(f"source_batch_id_{station_no}") or "").strip()
        try:
            source_batch_id = int(batch_raw) if batch_raw else None
        except ValueError:
            source_batch_id = None
        if (
            photo_no
            and original_no
            and source_batch_id is not None
            and (photo_no, original_no, source_batch_id) in allowed
        ):
            result = (request.form.get(f"result_{station_no}") or "").strip()
            note = (request.form.get(f"note_{station_no}") or "").strip()
            entries.append(
                {
                    "photo_no": photo_no,
                    "original_no": original_no,
                    "source_batch_id": source_batch_id,
                    "result": result,
                    "note": note,
                }
            )

    written = record_verification_bulk(db, entries)
    flash(
        f"清单 #{report_id} 的查验结果已保存：登记 {written} 份原件签注。"
        f"签注按原件版本归属，多份清单共用。",
        "success",
    )
    return redirect(url_for("web.report_detail", report_id=report_id))


@bp.get("/api/verifications")
def api_verifications():
    db = get_db()
    details = load_verification_details(db)
    return jsonify(
        ok=True,
        verifications=[
            {
                "photo_no": photo_no,
                "original_no": original_no,
                "source_batch_id": source_batch_id,
                **detail,
            }
            for (photo_no, original_no, source_batch_id), detail in sorted(
                details.items()
            )
        ],
    )

# ---- 样例文件与一键载入 / 重置 ----------------------------------------------

@bp.get("/sample-files/<path:name>")
def sample_file(name: str):
    if name not in SAMPLE_CHOICES:
        abort(404)
    return send_from_directory(current_app.config["SAMPLES_DIR"], name, as_attachment=True)


@bp.post("/seed-sample/<name>")
def seed_sample(name: str):
    if name not in SAMPLE_CHOICES:
        abort(404)
    path = Path(current_app.config["SAMPLES_DIR"]) / name
    try:
        summary = import_csv_text(
            get_db(),
            path.read_bytes(),
            filename=name,
            kind="sample",
        )
    except BatchRejected as rejected:
        flash(
            {"title": f"内置样例《{name}》未通过校验（不应发生）", "errors": rejected.errors},
            "error",
        )
        return redirect(url_for("web.index"))
    flash(
        f"已载入内置样例《{name}》：新增 {summary['inserted']} 条、"
        f"替换 {summary['replaced']} 条。可下载整册核查 CSV 查看判定结果。",
        "success",
    )
    return redirect(url_for("web.index"))


@bp.post("/reset")
def reset():
    reset_all(get_db())
    flash("已清空全部依据、批次记录与制表记录，可重新载入样例或上传 CSV。", "success")
    return redirect(url_for("web.index"))


# ---- 错误页 -----------------------------------------------------------------

@bp.errorhandler(413)
def too_large(_error):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, errors=["上传内容超过 16MB 上限"]), 413
    flash("上传文件超过 16MB 上限，请拆分批次后再传。", "error")
    return redirect(url_for("web.index"))
