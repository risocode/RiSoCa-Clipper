"""Clip jobs, history, and the public job view."""
from __future__ import annotations

from .dashboard_bridge import g, s

def _recovery_record(job: dict) -> dict:
    options = dict(job.get('options') or {})
    return {'id': str(job.get('id') or ''), 'options': options, 'status': job.get('status'), 'stage': job.get('stage'), 'progress': job.get('progress'), 'overall_progress': job.get('overall_progress', 0), 'message': job.get('message', ''), 'started_at': job.get('started_at'), 'updated_at': job.get('updated_at'), 'finished_at': job.get('finished_at'), 'error': job.get('error'), 'logs': list(job.get('logs') or [])[-20:], 'output_folder': job.get('output_folder'), 'analysis': dict(job.get('analysis') or {})}

def _write_job_recovery(job: dict, path: Path | None=None) -> None:
    """Remember an unfinished job so a restart can show that it stopped."""
    target = path or g('ACTIVE_JOB_PATH')
    status = str(job.get('status') or '')
    try:
        if status in {'complete', 'failed', 'cancelled'}:
            target.unlink(missing_ok=True)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix('.json.tmp')
        temporary.write_text(g('json').dumps(_recovery_record(job), ensure_ascii=False), encoding='utf-8')
        temporary.replace(target)
    except OSError:
        pass

def recover_unfinished_job(path: Path | None=None) -> dict | None:
    """Load a job that was still running when the dashboard last stopped."""
    target = path or g('ACTIVE_JOB_PATH')
    try:
        data = g('json').loads(target.read_text(encoding='utf-8'))
    except (OSError, g('json').JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict) or not g('re').fullmatch('[0-9a-fA-F]{32}', str(data.get('id') or '')):
        return None
    status = str(data.get('status') or '')
    if status in {'complete', 'failed', 'cancelled'}:
        return None
    if status != 'interrupted':
        data['status'] = 'interrupted'
        data['stage'] = 'interrupted'
        data['error'] = 'The dashboard stopped before this job finished. Source files were kept. Start the clip again.'
        data['message'] = data['error']
        _write_job_recovery(data, target)
    data['cancel_event'] = g('threading').Event()
    data.setdefault('logs', [])
    data.setdefault('analysis', {})
    data.setdefault('result', None)
    data.setdefault('started_at', g('time').time())
    g('JOBS')[str(data['id'])] = data
    _write_job_recovery(data, target)
    return data

def prepare_resume(job: dict) -> str:
    """Queue the same job again. Cached source, transcript, and highlights are reused."""
    if str(job.get('status') or '') not in {'interrupted', 'failed'}:
        raise ValueError('Resume is available after a job stops before it finishes.')
    stopped = str(job.get('stage') or '').replace('_', ' ').strip()
    job['status'] = 'queued'
    job['stage'] = 'queued'
    job['error'] = None
    job['progress'] = None
    job['finished_at'] = None
    where = f'after {stopped}' if stopped and stopped not in {'interrupted', 'failed', 'queued'} else 'from the last saved stage'
    job['message'] = f'Resuming {where}. Saved source, transcript, and highlight research are reused, and a clip that already finished is not rendered again.'
    return job['message']

def _record_ai_trace(job: dict, phase: str, text: str) -> None:
    """Keep the newest model activity for the dashboard's live window."""
    safe_phase = str(phase or 'working')
    if safe_phase not in {'working', 'thinking', 'answer'}:
        safe_phase = 'working'
    with g('LOCK'):
        job['ai_trace'] = {'phase': safe_phase, 'model': str((job.get('options') or {}).get('model') or ''), 'text': g('_redact_secrets')(str(text or ''))[-4000:], 'updated_at': g('time').time()}

def _event(job: dict, stage: str, percent, message: str, analysis: dict | None=None) -> None:
    safe_message = g('_redact_secrets')(str(message))[:240]
    timestamp = g('time').strftime('%Y-%m-%d %H:%M:%S')
    with g('LOCK'):
        previous_stage = job.get('stage')
        previous_progress = job.get('progress')
        if percent is None:
            stage_progress = previous_progress if previous_stage == stage else None
        else:
            stage_progress = max(0, min(100, round(percent, 1)))
        if stage in g('PROGRESS_RANGES'):
            start, end = g('PROGRESS_RANGES')[stage]
            local_progress = 0.0 if stage_progress is None else stage_progress / 100
            reported_overall = start + (end - start) * local_progress
            job['overall_progress'] = max(float(job.get('overall_progress', 0)), reported_overall)
        job['stage'] = stage
        job['status'] = stage
        job['progress'] = stage_progress
        job['message'] = safe_message
        if analysis:
            current = job.setdefault('analysis', {})
            current.update({key: value for key, value in analysis.items() if key != 'message'})
        job['updated_at'] = g('time').time()
        job['logs'].append({'time': g('time').time(), 'stage': stage, 'message': safe_message})
        job['logs'] = job['logs'][-60:]
    g('append_ai_log')(timestamp, stage, safe_message)
    _write_job_recovery(job)

def _clip_records(job: dict) -> list[dict]:
    records = []
    for source_index, clip in enumerate((job.get('result') or {}).get('shorts', [])):
        path = clip.get('clip_url')
        if not _inside_saved_clips(path):
            continue
        info = clip.get('video_info') or {}
        upload = clip.get('upload_metadata') or {}
        records.append({'clip_number': len(records) + 1, 'title': str(upload.get('title') or clip.get('title') or 'Clip'), 'start': float(clip.get('start_time') or 0), 'end': float(clip.get('end_time') or 0), 'duration': round(float(info.get('duration') or (clip.get('end_time') or 0) - (clip.get('start_time') or 0)), 2), 'natural_duration': clip.get('natural_duration'), 'duration_expanded': bool(clip.get('duration_expanded', False)), 'duration_note': clip.get('duration_note', ''), 'width': info.get('width'), 'height': info.get('height'), 'fps': info.get('fps'), 'video_codec': info.get('video_codec'), 'audio_codec': info.get('audio_codec'), 'size': info.get('size'), 'category': clip.get('category', 'other'), 'score': clip.get('score', 0), 'confidence': clip.get('confidence', 0), 'description': clip.get('description', ''), 'reason_selected': clip.get('reason_selected', ''), 'viewer_engagement': clip.get('viewer_engagement', ''), 'hook': clip.get('hook', clip.get('hook_sentence', '')), 'main_event': clip.get('main_event', ''), 'payoff': clip.get('payoff', ''), 'loudness_lufs': clip.get('loudness_lufs'), 'framing_info': clip.get('framing_info', {}), 'branding': g('public_branding_meta')(clip.get('branding')), 'evidence': clip.get('source_evidence', clip.get('evidence', [])), 'accepted': bool(upload.get('accepted', True)), 'source_index': source_index, 'url': f"/api/jobs/{job['id']}/clips/{source_index}/video?v={int(g('os').path.getmtime(path))}", 'r2_download_url': f"/api/jobs/{job['id']}/clips/{source_index}/r2-download" if clip.get('r2_object_key') else None, 'srt_url': f"/api/jobs/{job['id']}/clips/{source_index}/srt" if clip.get('captions_path') else None, 'ass_url': f"/api/jobs/{job['id']}/clips/{source_index}/ass" if clip.get('styled_captions_path') else None, 'upload': upload})
    return records

def _upload_package(job: dict) -> dict:
    clips = []
    for index, clip in enumerate((job.get('result') or {}).get('shorts', []), start=1):
        metadata = clip.get('upload_metadata') or {}
        clips.append({'clip_number': index, 'file': g('Path')(clip.get('clip_url') or '').name, 'start_seconds': float(clip.get('start_time') or 0), 'end_seconds': float(clip.get('end_time') or 0), 'title': metadata.get('title') or clip.get('title') or 'Clip', 'description': metadata.get('description', ''), 'hashtags': metadata.get('hashtags', []), 'tags': metadata.get('tags', []), 'category_id': metadata.get('category_id', '20'), 'publish_at': metadata.get('publish_at', ''), 'youtube_status': metadata.get('youtube_status', ''), 'youtube_video_id': metadata.get('youtube_video_id', ''), 'youtube_uploads': metadata.get('youtube_uploads') or {}, 'thumbnail_hooks': metadata.get('thumbnail_hooks', []), 'selected_thumbnail_hook': metadata.get('selected_thumbnail_hook', 0), 'accepted': bool(metadata.get('accepted', True)), 'category': clip.get('category', 'other'), 'engagement_score': clip.get('score', 0), 'reason_selected': clip.get('reason_selected', ''), 'evidence': clip.get('source_evidence', clip.get('evidence', []))})
    return {'source_url': job.get('options', {}).get('url', ''), 'clips': clips, 'note': 'Review titles, hashtags, and hook text before publishing. Views are not guaranteed.'}

def _output_root_for_job(job: dict) -> Path:
    options = job.get('options') or {}
    configured = options.get('output_dir')
    if configured:
        try:
            return g('_absolute_output_path')(configured)
        except (OSError, ValueError):
            pass
    folder = g('Path')(job.get('output_folder') or '')
    for root in (g('OUTPUT_ROOT'), g('LEGACY_OUTPUT_ROOT')):
        if folder.is_absolute() and folder.resolve().is_relative_to(root):
            return root
    return g('OUTPUT_ROOT')

def _inside_saved_clips(path, *, need_dir: bool = False) -> bool:
    """True when a clip file or folder is inside the saved clips folder, such as D:\\Youtube-Clip."""
    try:
        target = g('Path')(str(path or '')).resolve()
        root = g('Path')(g('OUTPUT_ROOT')).resolve()
    except (OSError, ValueError, RuntimeError):
        return False
    if target == root or not target.is_relative_to(root):
        return False
    if need_dir:
        return target.is_dir()
    return target.is_file() or target.is_dir()

def _history_entry_has_clips(item: dict) -> bool:
    """A saved video stays listed only while at least one of its clip files is still in that folder."""
    try:
        folder = g('Path')(str((item or {}).get('output_folder') or '')).resolve()
        record = g('HISTORY_DIR') / f"{(item or {}).get('id')}.json"
        payload = g('json').loads(record.read_text(encoding='utf-8'))
        job = payload.get('job') if isinstance(payload, dict) else None
        shorts = ((job or {}).get('result') or {}).get('shorts') or []
    except (OSError, ValueError, TypeError, KeyError):
        return False
    if not _inside_saved_clips(folder, need_dir=True):
        return False
    for clip in shorts:
        if not isinstance(clip, dict):
            continue
        try:
            path = g('Path')(str(clip.get('clip_url') or '')).resolve()
        except (OSError, ValueError):
            continue
        if path.is_file() and path.is_relative_to(folder):
            return True
    return False

def _known_output_root(folder: Path, preferred=None) -> Optional[Path]:
    folder = folder.resolve()
    roots = []
    if preferred:
        try:
            roots.append(g('_absolute_output_path')(preferred))
        except (OSError, ValueError):
            pass
    roots.extend((g('OUTPUT_ROOT'), g('LEGACY_OUTPUT_ROOT')))
    for root in dict.fromkeys(roots):
        if folder.is_relative_to(root):
            return root
    return None

def _persist_upload_package(job: dict) -> Path:
    folder = g('Path')(job.get('output_folder') or '').resolve()
    if not folder.is_relative_to(_output_root_for_job(job)) or not folder.is_dir():
        raise ValueError('The clip output folder is outside the configured clips folder.')
    path = folder / 'upload_metadata.json'
    temp_path = folder / 'upload_metadata.json.tmp'
    try:
        temp_path.write_text(g('json').dumps(_upload_package(job), ensure_ascii=False, indent=2), encoding='utf-8')
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
    return path

def _read_history_index() -> list[dict]:
    try:
        payload = g('json').loads(g('HISTORY_INDEX_PATH').read_text(encoding='utf-8'))
        entries = payload.get('jobs', []) if isinstance(payload, dict) else []
        return [item for item in entries if isinstance(item, dict) and g('re').fullmatch('[0-9a-f]{32}', str(item.get('id', '')))]
    except (OSError, ValueError, TypeError):
        return []

def _import_legacy_output_history() -> None:
    """Add earlier output folders with upload packages to the new history view."""
    known_folders = {str(item.get('output_folder') or '').casefold() for item in _read_history_index()}
    folders = []
    for root in (g('Path')(g('OUTPUT_ROOT')).resolve(),):
        try:
            folders.extend(((folder, root) for folder in root.iterdir()))
        except OSError:
            continue
    for folder, output_root in folders:
        try:
            resolved_folder = folder.resolve()
            if not folder.is_dir() or folder.is_symlink() or (not resolved_folder.is_relative_to(output_root)) or (str(resolved_folder).casefold() in known_folders):
                continue
            package = g('json').loads((resolved_folder / 'upload_metadata.json').read_text(encoding='utf-8'))
            package_clips = package.get('clips', []) if isinstance(package, dict) else []
            shorts = []
            timestamps = []
            for item in package_clips if isinstance(package_clips, list) else []:
                if not isinstance(item, dict):
                    continue
                name = g('Path')(str(item.get('file') or '')).name
                clip_path = resolved_folder / name
                if not name.lower().endswith('.mp4') or not clip_path.is_file():
                    continue
                info = g('probe_video')(str(clip_path))
                try:
                    start, end = (float(item.get('start_seconds') or 0), float(item.get('end_seconds') or 0))
                except (TypeError, ValueError):
                    start, end = (0.0, 0.0)
                shorts.append({'title': str(item.get('title') or clip_path.stem), 'start_time': start, 'end_time': end, 'duration': float(info.get('duration') or max(0, end - start)), 'category': str(item.get('category') or 'other'), 'score': int(item.get('engagement_score') or 0), 'reason_selected': str(item.get('reason_selected') or ''), 'evidence': item.get('evidence') or [], 'source_evidence': item.get('evidence') or [], 'clip_url': str(clip_path), 'video_info': info, 'upload_metadata': {'title': str(item.get('title') or clip_path.stem), 'description': str(item.get('description') or ''), 'hashtags': item.get('hashtags') or [], 'thumbnail_hooks': item.get('thumbnail_hooks') or [], 'selected_thumbnail_hook': item.get('selected_thumbnail_hook', 0), 'accepted': bool(item.get('accepted', True))}})
                timestamps.append(clip_path.stat().st_mtime)
            if not shorts:
                continue
            job_id = g('uuid').uuid5(g('uuid').NAMESPACE_URL, str(resolved_folder).casefold()).hex
            finished = max(timestamps)
            started = min(timestamps)
            options = {'url': str(package.get('source_url') or ''), 'num_clips': len(shorts), 'aspect_ratio': '9:16', 'quality': '2160', 'captions': True, 'provider': 'ollama', 'machine': 'runpod', 'endpoint': 'runpod-ollama', 'model': g('selected_text_model')(g('OLLAMA_MODEL')), 'output_dir': str(output_root), 'framing': 'full_blur', 'caption_position': 'bottom', 'caption_font_size': 50, 'caption_font_family': 'DejaVu Sans', 'caption_font_style': 'bold', 'caption_outline': 1, 'caption_shadow': 2, 'caption_highlight_color': 'yellow', 'analysis_depth': 'deep'}
            legacy_job = {'id': job_id, 'options': options, 'status': 'complete', 'stage': 'complete', 'progress': 100, 'overall_progress': 100, 'message': 'Imported from saved clip folder', 'started_at': started, 'finished_at': finished, 'updated_at': finished, 'logs': [{'time': finished, 'stage': 'complete', 'message': 'Imported from saved clip folder'}], 'result': {'source_path': None, 'transcript': {'duration': 0, 'segments': []}, 'shorts': shorts, 'candidates': [], 'analysis_summary': {}}, 'output_folder': str(resolved_folder), 'analysis': {}}
            _persist_history_job(legacy_job)
            known_folders.add(str(resolved_folder).casefold())
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, g('json').JSONDecodeError):
            continue

def _remember_job_ranges(job: dict, clips: list) -> None:
    """Save rendered timestamps so a later job on this video skips them."""
    source = str((job.get('options') or {}).get('url') or '').strip()
    if not source:
        return
    try:
        g('remember_clipped_ranges')(source, clips)
    except OSError:
        pass

def _persist_history_job(job: dict) -> None:
    """Save completed job details outside the temporary caches for later review."""
    if job.get('status') != 'complete' or not job.get('id'):
        return
    folder = g('Path')(job.get('output_folder') or '').resolve()
    if not folder.is_relative_to(_output_root_for_job(job)) or not folder.is_dir():
        raise ValueError('The completed clip folder is outside the configured output folder.')
    job_id = str(job['id'])
    if not g('re').fullmatch('[0-9a-f]{32}', job_id):
        raise ValueError('Invalid job identifier.')
    result = job.get('result') or {}
    transcript = result.get('transcript') or {}
    source_path = g('Path')(result.get('source_path') or '').resolve()
    if not source_path.is_file() or not source_path.is_relative_to(g('AI_ROOT').resolve()):
        source_path = None
    kept_clips = []
    for clip in result.get('shorts', []):
        item = dict(clip)
        clip_path = g('Path')(item.get('clip_url') or '').resolve()
        if not clip_path.is_file() or not clip_path.is_relative_to(folder):
            continue
        item['clip_url'] = str(clip_path)
        for key in ('captions_path', 'styled_captions_path'):
            value = item.get(key)
            if value:
                sidecar = g('Path')(value).resolve()
                item[key] = str(sidecar) if sidecar.is_file() and sidecar.is_relative_to(folder) else None
        kept_clips.append(item)
    if not kept_clips:
        raise ValueError('No saved clip files were found for this completed job.')
    stored_job = {'id': job_id, 'options': dict(job.get('options') or {}), 'status': 'complete', 'stage': 'complete', 'progress': 100, 'overall_progress': 100, 'message': str(job.get('message') or 'Clips are ready'), 'started_at': float(job.get('started_at') or g('time').time()), 'finished_at': float(job.get('finished_at') or g('time').time()), 'updated_at': float(job.get('updated_at') or g('time').time()), 'logs': list(job.get('logs') or []), 'error': None, 'metadata_error': job.get('metadata_error'), 'analysis': dict(job.get('analysis') or {}), 'output_folder': str(folder), 'output_dir': str(_output_root_for_job(job)), 'result': {'source_path': str(source_path) if source_path else None, 'transcript': {'duration': transcript.get('duration', 0), 'language': transcript.get('language'), 'segments': transcript.get('segments', [])}, 'shorts': kept_clips, 'candidates': list(result.get('candidates') or []), 'analysis_summary': dict(result.get('analysis_summary') or {})}}
    g('HISTORY_DIR').mkdir(parents=True, exist_ok=True)
    record_path = g('HISTORY_DIR') / f'{job_id}.json'
    temporary = record_path.with_suffix('.json.tmp')
    temporary.write_text(g('json').dumps({'version': 1, 'job': stored_job}, ensure_ascii=False), encoding='utf-8')
    temporary.replace(record_path)
    entries = [entry for entry in _read_history_index() if entry.get('id') != job_id]
    entries.append({'id': job_id, 'title': folder.name, 'source_url': str((job.get('options') or {}).get('url') or ''), 'output_folder': str(folder), 'clip_count': len(kept_clips), 'output_dir': str(_output_root_for_job(job)), 'started_at': stored_job['started_at'], 'finished_at': stored_job['finished_at']})
    entries.sort(key=lambda item: float(item.get('finished_at') or 0), reverse=True)
    index_temp = g('HISTORY_INDEX_PATH').with_suffix('.json.tmp')
    index_temp.write_text(g('json').dumps({'version': 1, 'jobs': entries}, ensure_ascii=False, indent=2), encoding='utf-8')
    index_temp.replace(g('HISTORY_INDEX_PATH'))

def _restore_history_job(job_id: str) -> dict | None:
    if not g('re').fullmatch('[0-9a-f]{32}', str(job_id)):
        return None
    with g('LOCK'):
        existing = g('JOBS').get(job_id)
    if existing:
        return existing
    path = g('HISTORY_DIR') / f'{job_id}.json'
    try:
        payload = g('json').loads(path.read_text(encoding='utf-8'))
        stored = payload.get('job') if isinstance(payload, dict) else None
        if not isinstance(stored, dict) or stored.get('id') != job_id:
            return None
        folder = g('Path')(stored.get('output_folder') or '').resolve()
        output_root = _known_output_root(folder, (stored.get('options') or {}).get('output_dir'))
        if not folder.is_dir() or output_root is None:
            return None
        stored_options = stored.get('options')
        if not isinstance(stored_options, dict):
            stored_options = {}
            stored['options'] = stored_options
        stored_options['output_dir'] = str(output_root)
        result = stored.get('result') if isinstance(stored.get('result'), dict) else {}
        source_path = g('Path')(result.get('source_path') or '').resolve()
        if not source_path.is_file() or not source_path.is_relative_to(g('AI_ROOT').resolve()):
            result['source_path'] = None
        clips = []
        for clip in result.get('shorts', []):
            if not isinstance(clip, dict):
                continue
            clip_path = g('Path')(clip.get('clip_url') or '').resolve()
            if not clip_path.is_file() or not clip_path.is_relative_to(folder):
                continue
            for key in ('captions_path', 'styled_captions_path'):
                value = clip.get(key)
                if value:
                    sidecar = g('Path')(value).resolve()
                    clip[key] = str(sidecar) if sidecar.is_file() and sidecar.is_relative_to(folder) else None
            clips.append(clip)
        if not clips:
            return None
        result['shorts'] = clips
        restored = {**stored, 'output_folder': str(folder), 'result': result, 'cancel_event': g('threading').Event()}
        with g('LOCK'):
            return g('JOBS').setdefault(job_id, restored)
    except (OSError, ValueError, TypeError, KeyError):
        return None

def _persist_history_safely(job: dict) -> None:
    try:
        _persist_history_job(job)
        job.pop('history_error', None)
    except (OSError, ValueError, TypeError) as exc:
        job['history_error'] = f'Clips are ready, but history could not be saved: {exc}'
        g('append_ai_log')(g('time').strftime('%Y-%m-%d %H:%M:%S'), 'history', job['history_error'])

def _apply_upload_ledger(job: dict) -> None:
    """Mark clips that already have a YouTube video so Schedule will not send them again."""
    if not job or job.get('status') != 'complete':
        return
    try:
        g('seed_uploaded_clips')(g('HISTORY_DIR'), (g('OUTPUT_ROOT'), g('LEGACY_OUTPUT_ROOT')))
    except OSError:
        pass
    source = str((job.get('options') or {}).get('url') or '')
    changed = False
    for clip in (job.get('result') or {}).get('shorts') or []:
        if not isinstance(clip, dict):
            continue
        metadata = clip.setdefault('upload_metadata', {})
        if not isinstance(metadata, dict):
            metadata = {}
            clip['upload_metadata'] = metadata
        video_id = str(metadata.get('youtube_video_id') or '').strip()
        if video_id:
            metadata['youtube_status'] = 'scheduled'
            g('ensure_channel_record')(metadata, 'default')
            if not g('match_upload')(source=source, start=clip.get('start_time'), end=clip.get('end_time'), file_path=clip.get('clip_url') or '', channel_id='default'):
                g('remember_upload')(source=source, start=clip.get('start_time'), end=clip.get('end_time'), file_path=clip.get('clip_url') or '', video_id=video_id, title=metadata.get('title') or clip.get('title') or '', publish_at=metadata.get('publish_at') or '', channel_id='default')
            continue
        known = g('match_upload')(source=source, start=clip.get('start_time'), end=clip.get('end_time'), file_path=clip.get('clip_url') or '', channel_id='default')
        if not known:
            continue
        metadata['youtube_video_id'] = known.get('youtube_video_id') or ''
        metadata['youtube_status'] = 'scheduled'
        metadata['youtube_error'] = ''
        if known.get('publish_at') and (not metadata.get('publish_at')):
            metadata['publish_at'] = known['publish_at']
        g('ensure_channel_record')(metadata, 'default')
        changed = True
    if changed:
        try:
            _persist_upload_package(job)
            _persist_history_safely(job)
        except (OSError, ValueError, TypeError):
            pass

def _public_job(job: dict) -> dict:
    _apply_upload_ledger(job)
    now = job.get('finished_at') or g('time').time()
    result = job.get('result') or {}
    candidates = []
    for index, item in enumerate(result.get('candidates', [])):
        candidates.append({key: item.get(key) for key in ('title', 'category', 'description', 'reason_selected', 'viewer_engagement', 'start_time', 'end_time', 'duration', 'score', 'confidence', 'hook', 'main_event', 'payoff', 'source_evidence', 'evidence')} | {'candidate_index': index})
    return {'id': job['id'], 'status': job['status'], 'stage': job['stage'], 'progress': job.get('progress'), 'overall_progress': job.get('overall_progress', 0), 'message': job.get('message', ''), 'elapsed': round(max(0, now - job['started_at']), 1), 'logs': list(job.get('logs', [])), 'error': job.get('error'), 'history_error': job.get('history_error'), 'clips': _clip_records(job), 'output_folder': job.get('output_folder'), 'output_dir': str(_output_root_for_job(job)), 'source_url': str(job.get('options', {}).get('url') or ''), 'upload_package_url': f"/api/jobs/{job['id']}/upload-package" if job.get('output_folder') else None, 'metadata_error': job.get('metadata_error'), 'analysis': dict(job.get('analysis', {})), 'analysis_summary': dict(result.get('analysis_summary', {})), 'candidates': candidates, 'options': {k: v for k, v in job['options'].items() if k != 'url'}, 'ai_trace': dict(job.get('ai_trace') or {}), 'caption_repair': dict(job.get('caption_repair') or {})}

def _run_job(job: dict) -> None:
    try:
        opening = str(job['options'].get('ai_plan') or 'Checking and preparing the YouTube source')
        _event(job, 'downloading', None, opening)
        result = g('generate_shorts')(job['options']['url'], num_clips=job['options']['num_clips'], aspect_ratio=job['options']['aspect_ratio'], download_format=job['options']['quality'], mode='local', captions=job['options']['captions'], ollama_model=job['options']['model'] if job['options']['provider'] == 'ollama' else None, llm_provider=job['options']['provider'], llm_model=job['options']['model'], copy_model=job['options'].get('copy_model') or None, ollama_machine=job['options'].get('machine') if job['options']['provider'] == 'ollama' else None, ollama_endpoint=job['options'].get('endpoint') if job['options']['provider'] == 'ollama' else None, framing=job['options']['framing'], caption_position=job['options']['caption_position'], caption_highlight_color=job['options']['caption_highlight_color'], caption_font_size=job['options']['caption_font_size'], caption_font_family=job['options']['caption_font_family'], caption_font_style=job['options']['caption_font_style'], caption_outline=job['options']['caption_outline'], caption_shadow=job['options']['caption_shadow'], caption_margin=job['options'].get('caption_margin', 23), output_root=job['options']['output_dir'], analysis_depth=job['options'].get('analysis_depth', 'deep'), branding_settings=g('_branding_settings_from')(job['options']), analysis_callback=lambda analysis: _event(job, 'finding_highlights' if 'candidates_discovered' in analysis else 'analyzing_video', None, analysis.get('message', 'Updating analysis results'), analysis), cancel_event=job['cancel_event'], progress_callback=lambda stage, percent, message: _event(job, stage, percent, message), activity_callback=lambda phase, text: _record_ai_trace(job, phase, text), vision_model=job['options'].get('vision_model') or None, min_clip_seconds=job['options'].get('min_clip_seconds'), clip_source=job['options'].get('clip_source') or 'highlights')
        if job['cancel_event'].is_set():
            raise RuntimeError('Job cancelled by user.')
        if job['options'].get('clip_source') == 'youtube_chapters' and result.get('chapter_count'):
            job['options']['num_clips'] = int(result['chapter_count'])
        successful = [clip for clip in result.get('shorts', []) if clip.get('clip_url') and g('os').path.isfile(clip['clip_url'])]
        if not successful:
            errors = [clip.get('error', 'Unknown render error') for clip in result.get('shorts', [])]
            raise RuntimeError('No clips were rendered. ' + '; '.join(errors[:3]))
        result['shorts'] = successful
        output_root = g('Path')(job['options']['output_dir']).resolve()
        final_folder = g('Path')(result.get('output_folder') or successful[0]['clip_url']).resolve()
        if not final_folder.is_relative_to(output_root) or not final_folder.is_dir():
            raise RuntimeError(f'Rendered clips were not saved in the configured output folder: {output_root}')
        for clip in successful:
            final_clip = g('Path')(clip['clip_url']).resolve()
            if not final_clip.is_file() or final_clip.stat().st_size <= 0 or (not final_clip.is_relative_to(final_folder)):
                raise RuntimeError(f'A final rendered clip is missing or empty: {final_clip}')
        for clip in successful:
            clip['upload_metadata'] = g('build_upload_metadata')(result.get('transcript', {}).get('segments', []), clip, job['options']['aspect_ratio'])
        g('assign_hourly_schedule')([clip['upload_metadata'] for clip in successful if clip.get('upload_metadata', {}).get('accepted', True)])
        if g('upload_enabled')():
            _event(job, 'uploading', 0, 'Copying finished clips to your private Cloudflare R2 bucket')
            uploaded = 0
            failures = 0
            for index, clip in enumerate(successful, start=1):
                if g('_copy_clip_to_r2')(job, clip, index):
                    uploaded += 1
                else:
                    failures += 1
                _event(job, 'uploading', round(index * 100 / len(successful)), f'Uploaded {uploaded} of {len(successful)} clips to Cloudflare R2')
            if failures:
                job['metadata_error'] = f'{uploaded} of {len(successful)} clips were copied to Cloudflare R2. {failures} upload(s) failed; every local clip remains available. Check the R2 settings and dashboard log.'
        folder = g('Path')(successful[0]['clip_url']).parent.resolve()
        with g('LOCK'):
            job['result'] = result
            job['output_folder'] = str(folder)
        try:
            _persist_upload_package(job)
        except (OSError, ValueError) as exc:
            with g('LOCK'):
                job['metadata_error'] = f'Clips are ready, but the upload details file could not be saved: {exc}'
        warning = (result.get('analysis_summary') or {}).get('warning')
        message = warning or f'Finished {len(successful)} playable clip(s) · saved to {final_folder}'
        _event(job, 'complete', 100, message[:240], result.get('analysis_summary'))
    except Exception as exc:
        if job['cancel_event'].is_set():
            _event(job, 'cancelled', None, 'Job stopped. Any finished clips remain in the output folder.')
        else:
            error_message = str(exc)
            denied_path = getattr(exc, 'filename', None)
            if denied_path:
                error_message = f'{error_message} (path: {denied_path})'
            safe_error = g('_redact_secrets')(error_message)
            with g('LOCK'):
                job['error'] = safe_error[:600]
            try:
                g('AI_LOGS_DIR').mkdir(parents=True, exist_ok=True)
                with (g('AI_LOGS_DIR') / 'dashboard-job-errors.log').open('a', encoding='utf-8') as error_log:
                    error_log.write(f"\n--- job {job['id']} ({type(exc).__name__}) ---\n")
                    error_log.write(g('traceback').format_exc())
            except OSError:
                pass
            _event(job, 'failed', None, safe_error[:240])
    finally:
        with g('LOCK'):
            job['finished_at'] = g('time').time()
            if g('ACTIVE_JOB') == job['id']:
                s('ACTIVE_JOB', None)
            completed = job.get('status') == 'complete'
        if completed:
            _persist_history_safely(job)
