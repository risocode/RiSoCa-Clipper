"""YouTube queue, schedule, and account routes."""
from __future__ import annotations

from .dashboard_bridge import g, s

_UPLOADS_IN_FLIGHT = set()

def _youtube_tags_from_title(title: str, youtube_format: str) -> list[str]:
    tags = ['Gaming']
    if youtube_format == 'short':
        tags.append('Shorts')
    for word in g('re').findall("[A-Za-z][A-Za-z0-9']{2,24}", title):
        clean = g('re').sub('[^A-Za-z0-9]', '', word)
        if len(clean) < 4 or clean.casefold() in {'this', 'that', 'with', 'from', 'your', 'they', 'them', 'have', 'what', 'when'}:
            continue
        label = clean if clean.isupper() else clean[:1].upper() + clean[1:]
        if label.casefold() not in {item.casefold() for item in tags}:
            tags.append(label)
        if len(tags) >= 8:
            break
    return tags

def _latest_complete_job() -> Optional[dict]:
    g('_import_legacy_output_history')()
    if not g('JOBS'):
        history = g('_read_history_index')()
        if history:
            g('_restore_history_job')(str(history[0].get('id', '')))
    with g('LOCK'):
        finished = [job for job in g('JOBS').values() if job.get('status') == 'complete' and (job.get('result') or {}).get('shorts')]
    if not finished:
        return None
    return max(finished, key=lambda item: item.get('finished_at') or item.get('started_at') or 0)

def _complete_job_by_id(job_id: str) -> Optional[dict]:
    job_id = str(job_id or '').strip()
    if not job_id:
        return None
    with g('LOCK'):
        job = g('JOBS').get(job_id)
    if job is None:
        job = g('_restore_history_job')(job_id)
    if job and job.get('status') == 'complete' and (job.get('result') or {}).get('shorts'):
        return job
    return None

def _jobs_for_upload_lineup() -> list[dict]:
    ids = []
    for item in g('_read_history_index')():
        job_id = str(item.get('id') or '')
        if job_id and job_id not in ids:
            ids.append(job_id)
    with g('LOCK'):
        for job_id in list(g('JOBS')):
            if job_id not in ids:
                ids.append(job_id)
    jobs = []
    for job_id in ids:
        job = _complete_job_by_id(job_id)
        if job and g('_inside_saved_clips')(job.get('output_folder'), need_dir=True) and job not in jobs:
            jobs.append(job)
    return jobs

def _channel_schedule_rows(rows: list, account_id: str) -> list[dict]:
    """Oldest folder first. Sent clips stay in title order, then the clips that are not on this channel."""
    grouped: list[list[dict]] = []
    current = None
    bucket: list[dict] = []
    for job, clip, _index in rows:
        job_id = str(job.get('id') or '')
        if job_id != current:
            current = job_id
            bucket = []
            grouped.append(bucket)
        metadata = clip.setdefault('upload_metadata', {})
        bucket.append(g('ensure_channel_record')(metadata, account_id))
    ordered = []
    for records in grouped:
        sent, waiting = [], []
        for record in records:
            video_id = str(record.get('youtube_video_id') or '').strip()
            status = record.get('youtube_status')
            if status == 'uploading' or video_id or status == 'scheduled':
                sent.append(record)
            else:
                waiting.append(record)
        ordered.extend(sent)
        ordered.extend(waiting)
    return ordered


def _realign_saved_times(rows: list, accounts: list, selected_account: str) -> bool:
    """Line every channel up from the next open time, oldest folder first."""
    account_ids = []
    for account in accounts:
        if not account.get('ready'):
            continue
        account_id = str(account.get('id') or 'default')
        if account_id not in account_ids:
            account_ids.append(account_id)
    if selected_account not in account_ids:
        account_ids.append(selected_account)
    changed = False
    for account_id in account_ids:
        records = _channel_schedule_rows(rows, account_id)
        for record in records:
            if 'insufficient authentication scopes' in str(record.get('youtube_error') or '').lower():
                record['youtube_error'] = ''
                changed = True
        moved, _updates = g('align_lineup_to_now')(records)
        if account_id == 'default':
            for _job, clip, _index in rows:
                metadata = clip.get('upload_metadata') or {}
                record = g('ensure_channel_record')(metadata, account_id)
                for key in ('publish_at', 'publish_at_utc', 'youtube_status', 'youtube_video_id', 'youtube_url', 'youtube_error'):
                    if key in record:
                        metadata[key] = record.get(key) or ''
        changed = changed or moved
    return changed


def _youtube_lineup_rows() -> list[tuple[dict, dict, int]]:
    """Every saved folder, oldest first, so the earliest publish times go to the oldest video."""
    jobs = _jobs_for_upload_lineup()
    by_id = {str(job.get('id') or ''): job for job in jobs}
    rows = []
    for job_id, index in g('upload_lineup')(jobs):
        job = by_id.get(job_id)
        shorts = (job.get('result') or {}).get('shorts', []) if job else []
        if job is None or index < 0 or index >= len(shorts):
            continue
        rows.append((job, shorts[index], index))
    return rows

def _refresh_processing(rows: list) -> None:
    """Ask YouTube once how sent videos are processing. A failed check leaves the saved result."""
    now = g('time').time()
    grouped = {}
    for job, metadata, video_id, account_id in rows:
        if now - float(metadata.get('youtube_processing_at') or 0) < 600:
            continue
        grouped.setdefault(account_id, []).append((job, metadata, video_id))
    dirty = []
    for account_id, items in grouped.items():
        try:
            found = g('video_processing_status')([video_id for _job, _metadata, video_id in items], account_id)
        except Exception:
            continue
        for job, metadata, video_id in items:
            info = found.get(video_id) or {}
            metadata['youtube_processing'] = info.get('processing') or info.get('upload_status') or ''
            metadata['youtube_processing_failure'] = info.get('failure_reason') or ''
            metadata['youtube_processing_at'] = now
            if job not in dirty:
                dirty.append(job)
    for job in dirty:
        try:
            g('_persist_upload_package')(job)
            g('_persist_history_safely')(job)
        except (OSError, ValueError, TypeError):
            pass


def _selected_account(requested: str = '') -> str:
    ids = g('account_ids')()
    requested = str(requested or '').strip()
    if requested in ids:
        return requested
    active = str(g('connection_status')().get('active_account_id') or '')
    if active in ids:
        return active
    return ids[0] if ids else 'default'


def _uploaded_youtube_clips(account_id: str = '') -> dict:
    """Clips already sent to the selected channel."""
    account_id = _selected_account(account_id)
    rows = []
    clips = []
    for job in _jobs_for_upload_lineup():
        g('_apply_upload_ledger')(job)
        for index, clip in enumerate((job.get('result') or {}).get('shorts') or []):
            if not isinstance(clip, dict):
                continue
            metadata = clip.setdefault('upload_metadata', {})
            view = g('channel_view')(metadata, account_id)
            video_id = str(view.get('youtube_video_id') or '').strip()
            if not video_id:
                continue
            path = clip.get('clip_url')
            if not g('_inside_saved_clips')(path):
                continue
            record = g('ensure_channel_record')(metadata, account_id)
            rows.append((job, record, video_id, account_id))
            info = clip.get('video_info') or {}
            clips.append({
                'job_id': job.get('id') or '',
                'source_title': g('Path')(str(job.get('output_folder') or '')).name or 'Untitled video',
                'index': index,
                'title': metadata.get('title') or clip.get('title') or 'Clip',
                'duration': round(float(info.get('duration') or (clip.get('end_time') or 0) - (clip.get('start_time') or 0)), 2),
                'url': f"/api/jobs/{job['id']}/clips/{index}/video?v={int(g('os').path.getmtime(path))}",
                'youtube_video_id': video_id,
                'youtube_url': view.get('youtube_url') or g('youtube_watch_url')(video_id),
                'youtube_status': view.get('youtube_status') or 'scheduled',
                'youtube_account_id': account_id,
                'processing': view.get('youtube_processing') or '',
                'failure_reason': view.get('youtube_processing_failure') or '',
            })
    _refresh_processing(rows)
    for clip, row in zip(clips, rows):
        record = row[1]
        clip['processing'] = record.get('youtube_processing') or ''
        clip['failure_reason'] = record.get('youtube_processing_failure') or ''
    status = g('connection_status')()
    return {'clips': clips, 'accounts': status.get('accounts') or [], 'selected_account_id': account_id}


def _youtube_accounts_page() -> dict:
    """Connection details for YT Connect. Channel names are read when they are not saved yet."""
    status = g('connection_status')()
    for account in list(status.get('accounts') or []):
        if account.get('ready') and not account.get('channel_title') and not account.get('scope_note') and not account.get('auth_error'):
            try:
                g('refresh_channel_profile')(account.get('id') or '')
            except Exception:
                pass
    status = g('connection_status')()
    status['redirect_uri'] = f"http://127.0.0.1:{g('PORT')}/api/youtube/oauth/callback"
    return status

def _youtube_queue(account_id: str = '') -> dict:
    account_id = _selected_account(account_id)
    status = g('connection_status')()
    status['redirect_uri'] = f"http://127.0.0.1:{g('PORT')}/api/youtube/oauth/callback"
    status['selected_account_id'] = account_id
    rows = _youtube_lineup_rows()
    stale = False
    for job, clip, index in rows:
        metadata = clip.setdefault('upload_metadata', {})
        record = g('ensure_channel_record')(metadata, account_id)
        flight = (str(job.get('id') or ''), index, account_id)
        if record.get('youtube_status') == 'uploading' and not str(record.get('youtube_video_id') or '').strip() and flight not in _UPLOADS_IN_FLIGHT:
            g('apply_channel_fields')(metadata, account_id, {'youtube_status': 'failed', 'youtube_error': record.get('youtube_error') or 'The upload stopped before YouTube confirmed the video. Retry sends this clip once.'})
            stale = True
    seen = []
    for job, _clip, _index in rows:
        if job not in seen:
            g('_apply_upload_ledger')(job)
            seen.append(job)
    repaired = _realign_saved_times(rows, list(status.get('accounts') or []), account_id)
    for _job, clip, _index in rows:
        record = g('ensure_channel_record')(clip.setdefault('upload_metadata', {}), account_id)
        if record.get('youtube_video_id') and 'insufficient authentication scopes' in str(record.get('youtube_error') or '').lower():
            record['youtube_error'] = ''
            repaired = True
    shortened = False
    for _job, clip, _index in rows:
        metadata = clip.setdefault('upload_metadata', {})
        current = str(metadata.get('title') or clip.get('hook_title') or clip.get('title') or '')
        short = g('_format_hook_title')(current)
        if short and short != current:
            metadata['title'] = short
            clip['title'] = short
            clip['hook_title'] = short
            shortened = True
    if shortened or repaired or stale:
        for job in seen:
            try:
                g('_persist_upload_package')(job)
                g('_persist_history_safely')(job)
            except (OSError, ValueError):
                pass
    latest = rows[-1][0] if rows else _latest_complete_job()
    clips = []
    for job, clip, source_index in rows:
        path = clip.get('clip_url')
        if not g('_inside_saved_clips')(path):
            continue
        info = clip.get('video_info') or {}
        upload = clip.get('upload_metadata') or {}
        view = g('channel_view')(upload, account_id)
        channels = []
        for account in status.get('accounts') or []:
            if not account.get('ready'):
                continue
            account_view = g('channel_view')(upload, account.get('id') or 'default')
            uploaded = bool(str(account_view.get('youtube_video_id') or '').strip()) or account_view.get('youtube_status') in {'scheduled', 'uploading'}
            channels.append({'id': account.get('id') or 'default', 'label': account.get('label') or 'YouTube', 'uploaded': uploaded, 'status': account_view.get('youtube_status') or 'ready'})
        clips.append({'job_id': job.get('id') or '', 'source_title': g('Path')(str(job.get('output_folder') or '')).name, 'file': g('Path')(str(path)).name, 'index': source_index, 'title': upload.get('title') or clip.get('title') or 'Clip', 'description': upload.get('description') or '', 'hashtags': upload.get('hashtags') or [], 'tags': upload.get('tags') or _youtube_tags_from_title(upload.get('title') or clip.get('title') or '', upload.get('youtube_format') or 'short'), 'category_label': upload.get('category_label') or 'Gaming', 'category_id': upload.get('category_id') or '20', 'privacy_status': 'private', 'made_for_kids': False, 'youtube_format': upload.get('youtube_format') or 'short', 'publish_at': view.get('publish_at') or '', 'publish_at_utc': view.get('publish_at_utc') or '', 'youtube_status': view.get('youtube_status') or 'ready', 'youtube_video_id': view.get('youtube_video_id') or '', 'youtube_account_id': account_id, 'youtube_error': view.get('youtube_error') or '', 'youtube_url': view.get('youtube_url') or g('youtube_watch_url')(view.get('youtube_video_id') or ''), 'accepted': bool(upload.get('accepted', True)), 'channels': channels, 'duration': round(float(info.get('duration') or (clip.get('end_time') or 0) - (clip.get('start_time') or 0)), 2), 'url': f"/api/jobs/{job['id']}/clips/{source_index}/video?v={int(g('os').path.getmtime(path))}", 'width': info.get('width'), 'height': info.get('height')})
    return {'job_id': latest.get('id') if latest else '', 'source_url': (latest or {}).get('options', {}).get('url', ''), 'clips': clips, **status}

def _clip_spoken_text(clip: dict, segments=None) -> str:
    from .youtube_chapters import CAPTION_MISSING_NOTE, chapter_spoken_lines
    parts = []
    for line in chapter_spoken_lines(segments or [], clip.get('start_time') or 0, clip.get('end_time') or 0):
        if line not in parts:
            parts.append(line)
    for item in clip.get('source_evidence') or clip.get('evidence') or []:
        if isinstance(item, dict):
            text = str(item.get('text') or item.get('quote') or '').strip()
        else:
            text = str(item or '').strip()
        if text and text not in parts:
            parts.append(text)
    for key in ('hook', 'hook_sentence', 'description', 'main_event', 'payoff'):
        text = ' '.join(str(clip.get(key) or '').split())
        if not text or text == CAPTION_MISSING_NOTE or text in parts:
            continue
        parts.append(text)
    return '\n'.join(parts)[:2500]

def _copy_improve_state() -> dict:
    with g('LOCK'):
        return dict(g('COPY_IMPROVE'))

def _set_copy_improve(*, running: bool, progress: float, message: str, error: str = '', done: int = 0, total: int = 0, job_id: str = '') -> None:
    with g('LOCK'):
        g('COPY_IMPROVE').update({'running': running, 'progress': max(0, min(100, round(progress, 1))), 'message': g('_redact_secrets')(message)[:240], 'error': g('_redact_secrets')(error)[:300], 'done': done, 'total': total, 'job_id': job_id})

def _improve_one_clip(job: dict, index: int, title: str = '', description: str = '') -> dict:
    """Rewrite one clip title and description, then save them on the job."""
    shorts = (job.get('result') or {}).get('shorts', [])
    if index < 0 or index >= len(shorts):
        raise ValueError('That clip is no longer in this job.')
    clip = shorts[index]
    metadata = dict(clip.get('upload_metadata') or {})
    if g('_clip_is_on_youtube')(clip):
        raise ValueError('This clip is already on YouTube and stays as it was sent.')
    current_title = ' '.join(str(title or metadata.get('title') or clip.get('title') or '').split())
    current_description = str(description or metadata.get('description') or '').strip()
    machine_id = 'desktop' if g('local_standalone_mode')() else 'runpod'
    spec = g('resolve_machine')(machine_id)
    transcript = _clip_spoken_text(clip, (job.get('result') or {}).get('transcript', {}).get('segments', []))
    copy_prompt = g('youtube_copy_prompt')({'title': current_title, 'description': current_description, 'youtube_format': metadata.get('youtube_format') or 'short', 'duration': clip.get('video_info', {}).get('duration') or '', 'transcript': transcript})
    job_options = job.get('options') or {}
    grok_copy = str(job_options.get('copy_model') or '').strip() if job_options.get('provider') == 'xai' else ''
    from .local.llm import call_local_llm
    if grok_copy:
        model = grok_copy
        raw = call_local_llm(copy_prompt, model=model, provider='xai')
    else:
        if spec.get('available') is False:
            raise RuntimeError(spec.get('unavailable_reason') or 'The AI machine is offline.')
        status = g('_ollama_status')(machine_id)
        if not status.get('reachable') or not status.get('models'):
            raise RuntimeError(status.get('message') or 'Local AI is not available.')
        inventory = [{'name': name, 'vision': 'vl' in name.casefold() or 'vision' in name.casefold()} for name in list(status.get('models') or [])]
        model = g('route_models')(inventory, 'automatic')['copy_model']
        raw = call_local_llm(copy_prompt, model=model, provider='ollama', base_url=spec['base_url'])
    improved = g('parse_youtube_copy')(raw, (metadata.get('youtube_format') or 'short') == 'short')
    metadata.update({'title': improved['title'], 'description': improved['description'], 'tags': improved['tags'], 'hashtags': improved['hashtags']})
    clip['upload_metadata'] = metadata
    clip['title'] = improved['title']
    clip['hook_title'] = improved['title']
    g('_persist_upload_package')(job)
    g('_persist_history_safely')(job)
    return {'index': index, 'model': model, **improved}

def _copy_improve_worker(job_id: str) -> None:
    """Rewrite every remaining title on the server so a page reload keeps going."""
    job = g('_complete_job_by_id')(job_id)
    shorts = ((job or {}).get('result') or {}).get('shorts', [])
    targets = [index for index, clip in enumerate(shorts) if not g('_clip_is_on_youtube')(clip)]
    total = len(targets)
    if not job or not total:
        _set_copy_improve(running=False, progress=0, message='These clips are already on YouTube.', total=0, job_id=job_id)
        return
    written = 0
    failed = 0
    last_error = ''
    for position, index in enumerate(targets, 1):
        _set_copy_improve(running=True, progress=(position - 1) / total * 100, message=f'Writing title {position} of {total}', done=position - 1, total=total, job_id=job_id)
        try:
            _improve_one_clip(job, index)
            written += 1
        except (RuntimeError, ValueError, TypeError, OSError) as exc:
            failed += 1
            last_error = g('_redact_secrets')(str(exc))[:300]
    if written and failed:
        message = f'Wrote {written} titles. {failed} stayed as they were.'
    elif written:
        message = f'Wrote {written} titles. Review them, then put the titles on the clips.'
    else:
        message = last_error or 'The titles could not be written.'
    _set_copy_improve(running=False, progress=100 if written else 0, message=message, error='' if written else last_error, done=written, total=total, job_id=job_id)

class YouTubeMixin:

    def _youtube_connect(self) -> None:
        redirect_uri = f"http://127.0.0.1:{g('PORT')}/api/youtube/oauth/callback"
        account_id = (g('parse_qs')(g('urlparse')(self.path).query).get('account') or [''])[0]
        try:
            target = g('authorization_url')(redirect_uri, account_id)
        except RuntimeError as exc:
            self._json(400, {'error': str(exc)})
            return
        self._redirect(target)

    def _youtube_oauth_callback(self) -> None:
        query = g('parse_qs')(g('urlparse')(self.path).query)
        state = (query.get('state') or [''])[0]
        code = (query.get('code') or [''])[0]
        if (query.get('error') or [''])[0] or not g('consume_oauth_state')(state) or (not code):
            self._redirect('/?youtube=denied')
            return
        try:
            g('exchange_authorization_code')(code, f"http://127.0.0.1:{g('PORT')}/api/youtube/oauth/callback")
            try:
                g('refresh_channel_profile')()
            except RuntimeError:
                pass
        except RuntimeError:
            self._redirect('/?youtube=denied')
            return
        self._redirect('/?youtube=connected')

    def _youtube_copy_model(self, models: list[str]) -> str:
        inventory = [{'name': name, 'vision': 'vl' in name.casefold() or 'vision' in name.casefold()} for name in models]
        return g('route_models')(inventory, 'automatic')['copy_model']

    def _youtube_transcript(self, clip: dict, segments=None) -> str:
        return _clip_spoken_text(clip, segments)

    def _improve_youtube_copy(self) -> None:
        if not _latest_complete_job():
            self._json(404, {'error': 'Finish a clip job before improving YouTube details.'})
            return
        try:
            body = self._read_json()
            job_id = str(body.get('job_id') or '').strip()
            job = _complete_job_by_id(job_id) if job_id else _latest_complete_job()
            if not job:
                raise ValueError('That clip is no longer in a finished job.')
            index = int(body.get('index', -1))
            improved = _improve_one_clip(job, index, str(body.get('title') or ''), str(body.get('description') or ''))
        except (RuntimeError, ValueError, TypeError, OSError) as exc:
            self._json(500, {'error': g('_redact_secrets')(str(exc))[:300]})
            return
        self._json(200, improved)

    def _start_copy_improve(self) -> None:
        try:
            body = self._read_json()
            job_id = str(body.get('job_id') or '').strip()
            job = _complete_job_by_id(job_id) if job_id else _latest_complete_job()
            if not job:
                raise ValueError('Finish a clip job before writing new titles.')
        except (ValueError, TypeError) as exc:
            self._json(400, {'error': str(exc)[:300]})
            return
        with g('LOCK'):
            if g('COPY_IMPROVE')['running'] or g('TITLE_REFRESH')['running']:
                self._json(409, {'error': 'A title update is already running.'})
                return
            g('COPY_IMPROVE').update({'running': True, 'progress': 0, 'message': 'Preparing titles', 'error': '', 'done': 0, 'total': 0, 'job_id': job['id']})
        g('threading').Thread(target=_copy_improve_worker, args=(job['id'],), name='clipper-copy-improve', daemon=True).start()
        self._json(202, {'copy_improve': _copy_improve_state()})

    def _schedule_youtube(self) -> None:
        job = _latest_complete_job()
        if not job:
            self._json(404, {'error': 'Finish a clip job before scheduling YouTube uploads.'})
            return
        status = g('connection_status')()
        if not status['connected']:
            self._json(400, {'error': 'Add the missing YouTube values to .env: ' + ', '.join(status['missing'])})
            return
        try:
            body = self._read_json(256 * 1024)
            updates = body.get('clips')
            if not isinstance(updates, list) or not updates:
                raise ValueError('Choose at least one clip to schedule.')
            now = g('datetime').now().astimezone()
            scheduled = []
            touched = []
            for update in updates:
                if not isinstance(update, dict):
                    raise ValueError('Clip details are missing.')
                job_id = str(update.get('job_id') or '').strip()
                job = _complete_job_by_id(job_id) if job_id else _latest_complete_job()
                if job is None:
                    raise ValueError('One of the clips is no longer in a finished job.')
                if job not in touched:
                    touched.append(job)
                shorts = (job.get('result') or {}).get('shorts', [])
                index = int(update.get('index', -1))
                if index < 0 or index >= len(shorts):
                    raise ValueError('One of the clips is no longer in this job.')
                clip = shorts[index]
                metadata = dict(clip.get('upload_metadata') or {})
                account_id = str(update.get('account_id') or '').strip() or _selected_account('')
                known = g('match_upload')(source=(job.get('options') or {}).get('url') or '', start=clip.get('start_time'), end=clip.get('end_time'), file_path=clip.get('clip_url') or '', channel_id=account_id)
                if g('channel_has_upload')(metadata, account_id) or known:
                    fields = {'youtube_status': 'scheduled', 'youtube_error': ''}
                    if known and not g('channel_view')(metadata, account_id).get('youtube_video_id'):
                        fields['youtube_video_id'] = known.get('youtube_video_id') or ''
                        if known.get('publish_at'):
                            fields['publish_at'] = known['publish_at']
                    g('apply_channel_fields')(metadata, account_id, fields)
                    clip['upload_metadata'] = metadata
                    continue
                title = g('_format_hook_title')(update.get('title') or '') or ' '.join(str(update.get('title') or '').split())
                description = str(update.get('description') or '').strip()
                raw_tags = update.get('tags')
                if isinstance(raw_tags, str):
                    raw_tags = [part for part in g('re').split('[,#]+', raw_tags) if part.strip()]
                tags = []
                for tag in raw_tags or []:
                    word = ' '.join(str(tag).lstrip('#').split())[:30]
                    if word and word.casefold() not in {item.casefold() for item in tags}:
                        tags.append(word)
                when = g('datetime').fromisoformat(str(update.get('publish_at') or ''))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=now.tzinfo)
                if not title or len(title) > 100:
                    raise ValueError(f'Clip {index + 1} title must be 1-100 characters.')
                if not description or len(description) > 5000:
                    raise ValueError(f'Clip {index + 1} description must be 1-5000 characters.')
                if when <= now + g('timedelta')(minutes=2):
                    saved = metadata.get('publish_at') or ''
                    saved_when = None
                    try:
                        saved_when = g('datetime').fromisoformat(str(saved))
                        if saved_when.tzinfo is None:
                            saved_when = saved_when.replace(tzinfo=now.tzinfo)
                    except ValueError:
                        saved_when = None
                    if not (saved_when and saved_when > now + g('timedelta')(minutes=2)):
                        g('repair_stale_publish_times')([clip_item.setdefault('upload_metadata', {}) for clip_item in shorts], now)
                        saved_when = None
                        try:
                            saved_when = g('datetime').fromisoformat(str(metadata.get('publish_at') or ''))
                            if saved_when and saved_when.tzinfo is None:
                                saved_when = saved_when.replace(tzinfo=now.tzinfo)
                        except ValueError:
                            saved_when = None
                    if not saved_when or saved_when <= now + g('timedelta')(minutes=2):
                        raise ValueError(f'Clip {index + 1} must publish at least a few minutes from now.')
                    when = saved_when
                metadata.update({'title': title, 'description': description, 'tags': tags[:15], 'hashtags': g('hashtags_in_text')(description), 'category_id': '20', 'category_label': 'Gaming', 'privacy_status': 'private', 'made_for_kids': False})
                g('apply_channel_fields')(metadata, account_id, {'publish_at': when.isoformat(timespec='seconds'), 'publish_at_utc': when.astimezone(g('timezone').utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'youtube_status': 'uploading', 'youtube_error': '', 'youtube_video_id': None})
                clip['upload_metadata'] = metadata
                clip['title'] = title
                clip['hook_title'] = title
                scheduled.append((job, clip, metadata, account_id, index))
        except (ValueError, TypeError) as exc:
            self._json(400, {'error': str(exc)[:300]})
            return

        def persist_touched() -> None:
            for item in touched:
                try:
                    g('_persist_upload_package')(item)
                    g('_persist_history_safely')(item)
                except (OSError, ValueError, TypeError):
                    pass
        if not scheduled:
            persist_touched()
            self._json(200, _youtube_queue(''))
            return
        stopped_for_limit = False
        scheduled_account = scheduled[0][3]
        for job, clip, metadata, account_id, index in scheduled:
            source = (job.get('options') or {}).get('url') or ''
            flight = (str(job.get('id') or ''), index, account_id)
            _UPLOADS_IN_FLIGHT.add(flight)
            clip['upload_metadata'] = metadata
            persist_touched()
            try:
                view = g('channel_view')(metadata, account_id)
                upload_meta = dict(metadata)
                upload_meta['publish_at'] = view.get('publish_at') or metadata.get('publish_at') or ''
                upload_meta['publish_at_utc'] = view.get('publish_at_utc') or metadata.get('publish_at_utc') or ''
                video_id = g('upload_scheduled_video')(g('Path')(clip['clip_url']), upload_meta, account_id)
                watch = g('youtube_watch_url')(video_id)
                g('apply_channel_fields')(metadata, account_id, {'youtube_video_id': video_id, 'youtube_url': watch, 'youtube_status': 'scheduled', 'youtube_error': ''})
                g('remember_upload')(source=source, start=clip.get('start_time'), end=clip.get('end_time'), file_path=clip.get('clip_url') or '', video_id=video_id, title=metadata.get('title') or '', publish_at=g('channel_view')(metadata, account_id).get('publish_at') or '', channel_id=account_id)
            except Exception as exc:
                message = g('_redact_secrets')(str(exc))[:300]
                g('apply_channel_fields')(metadata, account_id, {'youtube_status': 'failed', 'youtube_error': message, 'youtube_video_id': None})
                stopped_for_limit = g('upload_limit_error')(message)
            clip['upload_metadata'] = metadata
            persist_touched()
            _UPLOADS_IN_FLIGHT.discard(flight)
            if stopped_for_limit:
                break
        self._json(200, _youtube_queue(scheduled_account))
