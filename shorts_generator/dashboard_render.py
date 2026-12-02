"""Render one clip again and refresh titles."""
from __future__ import annotations

from .dashboard_bridge import g, s

def _set_caption_repair(job: dict, *, running: bool, progress: float, message: str, error: str='') -> None:
    with g('LOCK'):
        job['caption_repair'] = {'running': running, 'progress': max(0, min(100, round(progress, 1))), 'message': g('_redact_secrets')(message)[:240], 'error': g('_redact_secrets')(error)[:300]}
        job['updated_at'] = g('time').time()

def _clip_filename(path: Path) -> Path:
    """The clip's own filename, with no spoken-caption or edit suffix after the title."""
    source = g('Path')(path)
    stem = source.stem
    cut = len(stem)
    for marker in ('_spoken_', '_edit_'):
        index = stem.find(marker)
        if 0 < index < cut:
            cut = index
    return source.with_name(f'{stem[:cut]}.mp4')

def _publish_rendered_clip(rendered: Path, final: Path) -> Path:
    """Move a finished render onto the clip's own filename."""
    rendered = g('Path')(rendered)
    final = g('Path')(final)
    if rendered.resolve() == final.resolve():
        return final
    for suffix in ('.mp4', '.srt', '.ass'):
        source = rendered.with_suffix(suffix)
        if not source.is_file():
            continue
        target = final.with_suffix(suffix)
        if source.resolve() != target.resolve():
            source.replace(target)
    return final

def _remove_replaced_clip_files(previous: Path, current: Path) -> None:
    """Delete the clip this render replaced, including its caption files."""
    try:
        previous = g('Path')(previous).resolve()
        current = g('Path')(current).resolve()
    except OSError:
        return
    if previous == current or previous.parent != current.parent or (not previous.is_file()):
        return
    for path in (previous, previous.with_suffix('.srt'), previous.with_suffix('.ass')):
        try:
            if path.is_file() and path.resolve() != current:
                path.unlink()
        except OSError:
            pass

def _finished_spoken_file(clip: dict, folder: Path) -> Optional[Path]:
    """A chapter video that already has a caption file beside it."""
    video = g('Path')(str(clip.get('clip_url') or ''))
    captions = g('Path')(str(clip.get('captions_path') or ''))
    if captions.is_file() and captions.stat().st_size > 0 and video.is_file() and video.is_relative_to(folder):
        return video
    if not video.name:
        return None
    prefix = f"{video.stem.split('_spoken_')[0]}_spoken_"
    candidates = []
    for path in folder.glob('*_spoken_*.mp4'):
        sidecar = path.with_suffix('.srt')
        if path.stem.startswith(prefix) and path.is_file() and (path.stat().st_size > 0) and sidecar.is_file() and (sidecar.stat().st_size > 0):
            candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)

def rerender_chapter_spoken_captions(job: dict, *, transcribe=None, crop=None, progress=None) -> dict:
    """Transcribe the cached source once and redraw each chapter short with those words.

    Chapter start, end, title, and saved upload details stay as they are.
    """
    from .youtube_chapters import CAPTION_MISSING_NOTE
    if job.get('status') != 'complete':
        raise ValueError('Spoken captions can be added after the chapter shorts finish.')
    options = job.get('options') or {}
    if options.get('clip_source') != 'youtube_chapters':
        raise ValueError('Spoken captions are added for YouTube chapter shorts.')
    if not options.get('captions', True):
        raise ValueError('Turn captions on before adding spoken captions.')
    result = job.get('result') or {}
    shorts = result.get('shorts') or []
    if not shorts:
        raise ValueError('This job has no chapter shorts to update.')
    source_path = g('Path')(result.get('source_path') or '').resolve()
    folder = g('Path')(job.get('output_folder') or '').resolve()
    output_root = g('_output_root_for_job')(job)
    if not source_path.is_file() or not folder.is_relative_to(output_root) or (not folder.is_dir()):
        raise ValueError("The cached source or this clip's output folder is unavailable.")
    report = progress or (lambda _percent, _message: None)
    saved_segments = list((result.get('transcript') or {}).get('segments') or [])
    if saved_segments:
        segments = saved_segments
        duration = float((result.get('transcript') or {}).get('duration') or 0)
    else:
        report(0, 'Transcribing the spoken words')
        if transcribe is None:
            from .local.transcriber import transcribe_local

            def _transcribe_progress(percent, message):
                report((percent or 0) * 0.4, message or 'Transcribing the spoken words')
            transcript = transcribe_local(str(source_path), cache_dir=str(source_path.parent), progress_callback=_transcribe_progress)
        else:
            transcript = transcribe(str(source_path), cache_dir=str(source_path.parent))
        segments = list((transcript or {}).get('segments') or [])
        duration = float((transcript or {}).get('duration') or 0)
        result['transcript'] = {'segments': segments, 'duration': duration}
    if not segments:
        return {'added': False, 'message': CAPTION_MISSING_NOTE, 'count': 0}
    source_duration = float(g('probe_video')(str(source_path)).get('duration') or 0)
    render_options = g('_options_with_current_render_settings')(options)
    crop_fn = crop or g('crop_clip_local')
    updated = 0
    total = len(shorts)
    for index, clip in enumerate(shorts, start=1):
        if _clip_is_on_youtube(clip):
            continue
        start = float(clip.get('start_time') or 0)
        end = float(clip.get('end_time') or 0)
        if end <= start or (source_duration and end > source_duration + 0.05):
            raise ValueError('A chapter cut no longer fits inside the source video.')
        previous_path = g('Path')(clip.get('clip_url') or '').resolve()
        if not previous_path.is_file() or not previous_path.is_relative_to(folder):
            raise ValueError('A chapter short is no longer in its output folder.')
        report(index / total * 100, f'Chapter {index} of {total}')
        existing = _finished_spoken_file(clip, folder)
        if existing is not None:
            reusable = existing
            if not (clip.get('captions_path') and g('Path')(str(clip.get('captions_path'))).is_file()):
                try:
                    probed = g('probe_video')(str(existing))
                except Exception:
                    probed = {}
                if float(probed.get('duration') or 0) <= 0.5:
                    reusable = None
                    leftover = existing.with_name(existing.name + '.incomplete')
                    try:
                        existing.replace(leftover)
                    except OSError:
                        pass
            if reusable is not None:
                if reusable != previous_path:
                    metadata = dict(clip.get('upload_metadata') or {})
                    description = str(clip.get('description') or '')
                    hook_title = ' '.join(str(clip.get('hook_title') or clip.get('title') or '').split())
                    adopted = {**clip, 'clip_url': str(reusable), 'video_info': g('probe_video')(str(reusable)), 'loudness_lufs': g('measure_loudness')(str(reusable)), 'title': hook_title, 'hook_title': hook_title, 'description': 'YouTube chapter' if description == CAPTION_MISSING_NOTE else description, 'upload_metadata': metadata, 'captions_path': str(reusable.with_suffix('.srt')), 'styled_captions_path': str(reusable.with_suffix('.ass')) if reusable.with_suffix('.ass').is_file() else None}
                    if g('upload_enabled')() and (not g('_copy_clip_to_r2')(job, adopted, index)):
                        job['metadata_error'] = 'The captioned clip is saved locally, but its Cloudflare copy could not be updated.'
                    shorts[index - 1] = adopted
                    g('_persist_history_safely')(job)
                    _remove_replaced_clip_files(previous_path, reusable)
                updated += 1
                continue
        hook_title = ' '.join(str(clip.get('hook_title') or clip.get('title') or '').split())
        if not hook_title:
            raise ValueError('A chapter short is missing its title.')
        final_path = _clip_filename(previous_path)
        work_path = folder / f".{final_path.stem}.{g('uuid').uuid4().hex[:6]}.part.mp4"
        branding = g('select_clip_branding')(g('_branding_settings_from')(render_options), previous=clip.get('branding'), mode='retain')
        try:
            crop_fn(str(source_path), start, end, render_options.get('aspect_ratio', '9:16'), str(work_path), transcript_segments=segments, captions=True, framing=render_options.get('framing', 'full_blur'), caption_position=render_options.get('caption_position', 'bottom'), caption_highlight_color=render_options.get('caption_highlight_color', 'yellow'), caption_font_size=render_options.get('caption_font_size', 50), caption_font_family=render_options.get('caption_font_family', 'DejaVu Sans'), caption_font_style=render_options.get('caption_font_style', 'bold'), caption_outline=render_options.get('caption_outline', 1), caption_shadow=render_options.get('caption_shadow', 2), caption_margin=render_options.get('caption_margin', 23), branding_settings=g('_branding_settings_from')(render_options), branding_selection=branding, branding_mode='retain', hook_title=hook_title)
            if not work_path.with_suffix('.srt').is_file():
                raise RuntimeError('The spoken transcript did not produce captions for a chapter.')
            new_path = _publish_rendered_clip(work_path, final_path)
        except Exception:
            for suffix in ('.mp4', '.srt', '.ass'):
                try:
                    work_path.with_suffix(suffix).unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        metadata = dict(clip.get('upload_metadata') or {})
        description = str(clip.get('description') or '')
        refreshed = {**clip, 'start_time': start, 'end_time': end, 'duration': round(end - start, 2), 'clip_url': str(new_path), 'video_info': g('probe_video')(str(new_path)), 'loudness_lufs': g('measure_loudness')(str(new_path)), 'branding': g('public_branding_meta')(branding), 'title': hook_title, 'hook_title': hook_title, 'description': 'YouTube chapter' if description == CAPTION_MISSING_NOTE else description, 'upload_metadata': metadata}
        srt = new_path.with_suffix('.srt')
        ass = new_path.with_suffix('.ass')
        refreshed['captions_path'] = str(srt) if srt.is_file() else None
        refreshed['styled_captions_path'] = str(ass) if ass.is_file() else None
        if not refreshed['captions_path']:
            raise RuntimeError('The spoken transcript did not produce captions for a chapter.')
        if g('upload_enabled')() and (not g('_copy_clip_to_r2')(job, refreshed, index)):
            job['metadata_error'] = 'The captioned clip is saved locally, but its Cloudflare copy could not be updated.'
        shorts[index - 1] = refreshed
        updated += 1
        g('_persist_history_safely')(job)
        _remove_replaced_clip_files(previous_path, new_path)
    report(100, 'Spoken captions added')
    return {'added': True, 'message': 'Spoken captions added', 'count': updated}

def _chapter_caption_worker(job: dict) -> None:
    try:
        outcome = rerender_chapter_spoken_captions(job, progress=lambda percent, message: _set_caption_repair(job, running=True, progress=percent, message=message))
        with g('LOCK'):
            job['message'] = outcome['message']
        _set_caption_repair(job, running=False, progress=100 if outcome['added'] else 0, message=outcome['message'])
        g('_persist_history_safely')(job)
    except Exception as exc:
        _set_caption_repair(job, running=False, progress=0, message='Spoken captions were not added', error=str(exc))

def _edit_clip_floor(job: dict, clip: dict) -> float:
    """Shortest length Update clip will keep.

    A YouTube chapter, and any clip that is already under the form minimum,
    can stay under one minute. A highlight edit still uses the form minimum.
    """
    options = job.get('options') or {}
    form_floor = float(g('normalize_min_clip_seconds')(options.get('min_clip_seconds', g('MIN_CLIP_SECONDS'))))
    if options.get('clip_source') == 'youtube_chapters':
        return 3.0
    try:
        current = float(clip.get('end_time') or 0) - float(clip.get('start_time') or 0)
    except (TypeError, ValueError):
        current = 0.0
    if 0 < current < form_floor:
        return 3.0
    return form_floor

def _edited_hook_title(body: dict, clip: dict) -> str:
    """Use the title from this edit when the page sent one."""
    if 'title' in body and body.get('title') is not None:
        title = ' '.join(str(body.get('title') or '').split()).strip()
        if not title or len(title) > 100:
            raise ValueError('The clip title must be 1-100 characters.')
        return title
    saved = (clip.get('upload_metadata') or {}).get('title') or clip.get('hook_title') or clip.get('title') or ''
    return ' '.join(str(saved).split()).strip()

def _title_refresh_state() -> dict:
    with g('LOCK'):
        return dict(g('TITLE_REFRESH'))

def _set_title_refresh(*, running: bool, progress: float, message: str, error: str='', done: int=0, total: int=0) -> None:
    with g('LOCK'):
        g('TITLE_REFRESH').update({'running': running, 'progress': max(0, min(100, round(progress, 1))), 'message': g('_redact_secrets')(message)[:240], 'error': g('_redact_secrets')(error)[:300], 'done': done, 'total': total})

def _clip_is_on_youtube(clip: dict) -> bool:
    """A clip already sent to any channel, or currently being sent, stays out of later edits."""
    metadata = clip.get('upload_metadata') or {}
    return bool(g('clip_sent_on_any_channel')(metadata))

def _clip_needs_title_refresh(clip: dict) -> bool:
    """A finished clip that is not already on YouTube can get the new title."""
    if _clip_is_on_youtube(clip):
        return False
    metadata = clip.get('upload_metadata') or {}
    title = ' '.join(str(metadata.get('title') or clip.get('hook_title') or clip.get('title') or '').split())
    return bool(title) and len(title) <= 100

def _saved_clip_title(clip: dict) -> str:
    metadata = clip.get('upload_metadata') or {}
    return ' '.join(str(metadata.get('title') or clip.get('hook_title') or clip.get('title') or '').split())

def _clip_title_highlight(title: str, phrase: str='') -> str:
    chosen = ' '.join(str(phrase or '').split())
    if chosen:
        return chosen
    return g('classify_title_highlights')([title], g('ask_title_model'))[0]

def rerender_one_clip(job: dict, index: int, *, start: float, end: float, hook_title: str, branding_mode: str='retain', title_highlight: str='') -> None:
    """Draw one clip again with the given title and replace the previous file."""
    if job.get('status') != 'complete':
        raise ValueError('Clip timing can be adjusted after rendering finishes.')
    shorts = (job.get('result') or {}).get('shorts', [])
    if not 0 <= index < len(shorts):
        raise ValueError('That clip is no longer available.')
    clip = shorts[index]
    if _clip_is_on_youtube(clip):
        raise ValueError('This clip is already on YouTube and stays as it was sent.')
    source_path = g('Path')(job['result'].get('source_path') or '').resolve()
    folder = g('Path')(job.get('output_folder') or '').resolve()
    output_root = g('_output_root_for_job')(job)
    if not source_path.is_file() or not folder.is_relative_to(output_root) or (not folder.is_dir()):
        raise ValueError("The cached source or this clip's output folder is unavailable.")
    source_duration = float(g('probe_video')(str(source_path)).get('duration') or 0)
    clip_floor = _edit_clip_floor(job, clip)
    if start < 0 or end <= start or end > source_duration or (end - start < clip_floor):
        shown = int(clip_floor) if clip_floor == int(clip_floor) else clip_floor
        raise ValueError(f'The edited clip must be at least {shown} seconds and stay inside the source video. Longer clips are allowed.')
    title = ' '.join(str(hook_title or '').split())
    if not title or len(title) > 100:
        raise ValueError('The clip title must be 1-100 characters.')
    previous_path = g('Path')(clip['clip_url']).resolve()
    if not previous_path.is_relative_to(output_root):
        raise ValueError('The existing clip is outside the configured output folder.')
    created = []
    original_clip = clip
    try:
        final_path = _clip_filename(previous_path)
        work_path = folder / f".{final_path.stem}.{g('uuid').uuid4().hex[:6]}.part.mp4"
        created.append(work_path)
        mode = branding_mode if branding_mode in {'retain', 'reroll', 'new'} else 'retain'
        options = g('_options_with_current_render_settings')(job.get('options'))
        branding = g('select_clip_branding')(g('_branding_settings_from')(options), previous=clip.get('branding'), mode=mode)
        phrase = _clip_title_highlight(title, title_highlight)
        branding = dict(branding)
        branding['title_highlight'] = g('join_title_highlights')(phrase, branding.get('title_highlight'))
        g('crop_clip_local')(str(source_path), start, end, options.get('aspect_ratio', '9:16'), str(work_path), transcript_segments=(job['result'].get('transcript') or {}).get('segments', []), captions=bool(options.get('captions', True)), framing=options.get('framing', 'full_blur'), caption_position=options.get('caption_position', 'bottom'), caption_highlight_color=options.get('caption_highlight_color', 'yellow'), caption_font_size=options.get('caption_font_size', 50), caption_font_family=options.get('caption_font_family', 'DejaVu Sans'), caption_font_style=options.get('caption_font_style', 'bold'), caption_outline=options.get('caption_outline', 1), caption_shadow=options.get('caption_shadow', 2), caption_margin=options.get('caption_margin', 23), vision_fn=g('_job_vision_function')(options), branding_settings=g('_branding_settings_from')(options), branding_selection=branding, branding_mode=mode, hook_title=title)
        for suffix in ('.srt', '.ass'):
            sidecar = work_path.with_suffix(suffix)
            if sidecar.exists():
                created.append(sidecar)
        new_path = _publish_rendered_clip(work_path, final_path)
        created.clear()
        metadata = dict(clip.get('upload_metadata') or {})
        metadata['title'] = title
        updated = {**clip, 'start_time': start, 'end_time': end, 'duration': round(end - start, 2), 'clip_url': str(new_path), 'video_info': g('probe_video')(str(new_path)), 'loudness_lufs': g('measure_loudness')(str(new_path)), 'branding': g('public_branding_meta')(branding), 'title': title, 'hook_title': title, 'title_highlight': phrase, 'upload_metadata': metadata}
        if options.get('captions'):
            srt = new_path.with_suffix('.srt')
            ass = new_path.with_suffix('.ass')
            updated['captions_path'] = str(srt) if srt.is_file() else None
            updated['styled_captions_path'] = str(ass) if ass.is_file() else None
        if g('upload_enabled')() and (not g('_copy_clip_to_r2')(job, updated, index + 1)):
            job['metadata_error'] = 'The edited clip is saved locally, but its Cloudflare copy could not be updated. Check the dashboard log.'
        shorts[index] = updated
        g('_remember_job_ranges')(job, [{'start_time': clip.get('start_time'), 'end_time': clip.get('end_time')}, {'start_time': start, 'end_time': end, 'title': title}])
        g('_persist_upload_package')(job)
        g('_persist_history_safely')(job)
        _remove_replaced_clip_files(previous_path, new_path)
    except Exception:
        try:
            shorts[index] = original_clip
        except (IndexError, TypeError):
            pass
        for path in created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise

def _title_refresh_targets(overrides: Optional[list]=None) -> list[tuple]:
    """Clips on the open screen, using each title field. Uploaded clips stay as they are."""
    if overrides:
        targets = []
        seen = set()
        for item in overrides:
            if not isinstance(item, dict):
                continue
            job_id = str(item.get('job_id') or '')
            try:
                index = int(item.get('index', -1))
            except (TypeError, ValueError):
                continue
            if (job_id, index) in seen:
                continue
            seen.add((job_id, index))
            job = g('_complete_job_by_id')(job_id)
            shorts = (job.get('result') or {}).get('shorts', []) if job else []
            if job is None or not 0 <= index < len(shorts):
                continue
            clip = shorts[index]
            if not _clip_needs_title_refresh(clip):
                continue
            title = ' '.join(str(item.get('title') or '').split()) or _saved_clip_title(clip)
            if not title or len(title) > 100:
                continue
            try:
                start = float(item['start']) if item.get('start') is not None else float(clip.get('start_time') or 0)
                end = float(item['end']) if item.get('end') is not None else float(clip.get('end_time') or 0)
            except (TypeError, ValueError, KeyError):
                start = float(clip.get('start_time') or 0)
                end = float(clip.get('end_time') or 0)
            mode = str(item.get('branding_mode') or 'retain').strip().lower()
            if mode not in {'retain', 'reroll', 'new'}:
                mode = 'retain'
            targets.append((job, index, title, start, end, mode))
        return targets
    targets = []
    for job, clip, index in g('_youtube_lineup_rows')():
        if not _clip_needs_title_refresh(clip):
            continue
        targets.append((job, index, _saved_clip_title(clip), float(clip.get('start_time') or 0), float(clip.get('end_time') or 0), 'retain'))
    return targets

def _title_refresh_worker(targets: list[tuple]) -> None:
    failed = 0
    total = len(targets)
    error = ''
    try:
        saved = g('_load_render_settings')()
        with g('LOCK'):
            g('RENDER_SETTINGS').clear()
            g('RENDER_SETTINGS').update(saved)
        _set_title_refresh(running=True, progress=0, message='Choosing yellow words', done=0, total=total)
        phrases = g('classify_title_highlights')([title for _job, _index, title, _start, _end, _mode in targets], g('ask_title_model'))
        for position, ((job, index, title, start, end, mode), phrase) in enumerate(zip(targets, phrases), 1):
            _set_title_refresh(running=True, progress=(position - 1) / total * 100, message=f'Clip {position} of {total}', done=position - 1, total=total)
            try:
                rerender_one_clip(job, index, start=start, end=end, hook_title=title, branding_mode=mode, title_highlight=phrase)
            except Exception as exc:
                failed += 1
                error = str(exc)
        updated = total - failed
        message = 'Clips updated' if not failed else f'Updated {updated} clips. {failed} could not be rendered.'
        _set_title_refresh(running=False, progress=100, message=message, error=error, done=updated, total=total)
    except Exception as exc:
        _set_title_refresh(running=False, progress=0, message='Clips were not updated', error=str(exc), total=total)
