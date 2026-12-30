import asyncio
from http import HTTPStatus

from sanic import Blueprint
from sanic.request import Request
from sanic_ext import validate
from sanic_ext.extensions.openapi import openapi

from wrolpi.api_utils import json_response
from wrolpi.common import logger, wrol_mode_check
from wrolpi.errors import InvalidOrderBy, InvalidJob, ValidationError
from wrolpi.jobs import find_active_job
from wrolpi.schema import JSONErrorResponse
from wrolpi.worker_client import get_worker_url
from . import lib
from .. import schema
from ..errors import UnknownVideo
from ..transcode import transcode_video_job, validate_transcode_request, REMOVE_VIDEO, REMOVE_AUDIO
from ..trim import find_keyframe, find_trim_start, trim_video_job, validate_trim_request
from ..whisper import generate_video_captions_job, LANGUAGE_PATTERN

video_bp = Blueprint('Video', '/api/videos')

logger = logger.getChild(__name__)


@video_bp.get('/<file_group_id:int>')
@openapi.description('Get Video information')
@openapi.response(HTTPStatus.OK, schema.VideoResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
def video_get(request: Request, file_group_id: int):
    skip_viewed = request.args.get('skip_viewed', '').lower() == 'true'
    # Marking the Video viewed is a write.
    with request.ctx.db.write() as session:
        video, previous_video, next_video = lib.get_video_for_app(session, file_group_id, skip_viewed=skip_viewed)
    return json_response({'file_group': video, 'prev': previous_video, 'next': next_video})


@video_bp.put('/<file_group_id:int>')
@openapi.description('Edit a Video\'s details.  Written to its info json; the Video is validated again.')
@openapi.body({'application/json': schema.VideoUpdateRequest})
@openapi.response(HTTPStatus.OK, schema.VideoResponse)
@openapi.response(HTTPStatus.BAD_REQUEST, JSONErrorResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
@validate(schema.VideoUpdateRequest)
@wrol_mode_check
async def video_update(request: Request, file_group_id: int, body: schema.VideoUpdateRequest):
    with request.ctx.db.write() as session:
        lib.update_video(session, file_group_id, title=body.title, description=body.description)
        video, previous_video, next_video = lib.get_video_for_app(session, file_group_id)
    return json_response({'file_group': video, 'prev': previous_video, 'next': next_video})


@video_bp.get('/<file_group_id:int>/comments')
@openapi.description('Get Video comments')
@openapi.response(HTTPStatus.OK, schema.VideoCommentsResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
def video_get_comments(request: Request, file_group_id: int):
    video = lib.get_video(request.ctx.session, file_group_id)
    return json_response({'comments': video.get_comments()})


@video_bp.get('/<file_group_id:int>/description')
@openapi.description('Get Video description')
@openapi.response(HTTPStatus.OK, schema.VideoDescriptionResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
def video_get_description(request: Request, file_group_id: int):
    video = lib.get_video(request.ctx.session, file_group_id)
    return json_response({'description': video.get_description()})


@video_bp.get('/<file_group_id:int>/captions')
@openapi.description('Get Video captions')
@openapi.response(HTTPStatus.OK, schema.VideoCaptionsResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
def video_get_captions(request: Request, file_group_id: int):
    video = lib.get_video(request.ctx.session, file_group_id)
    return json_response({'captions': video.get_caption_chunks()})


@video_bp.post('/<file_group_id:int>/transcode')
@openapi.description('Queue a Job which transcodes the Video to the requested codecs/container.')
@openapi.body({'application/json': schema.VideoTranscodeRequest})
@openapi.response(HTTPStatus.OK, schema.VideoTranscodeResponse)
@openapi.response(HTTPStatus.BAD_REQUEST, JSONErrorResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
@validate(schema.VideoTranscodeRequest)
@wrol_mode_check
async def video_transcode(request: Request, file_group_id: int, body: schema.VideoTranscodeRequest):
    try:
        validate_transcode_request(body.video_codec, body.audio_codec, body.container, body.fragmented)
    except ValueError as e:
        raise InvalidJob(str(e))
    # Raises UnknownVideo (404) before anything is queued.
    video = lib.get_video(request.ctx.session, file_group_id)
    is_audio = (video.file_group.mimetype or '').startswith('audio/')
    if is_audio and body.video_codec and body.video_codec != REMOVE_VIDEO:
        raise InvalidJob(f'This is an audio file; it has no video stream to transcode to {body.video_codec}')
    if is_audio and body.audio_codec == REMOVE_AUDIO:
        raise InvalidJob('This is an audio file; removing its audio would leave nothing')
    if body.video_codec == REMOVE_VIDEO and not is_audio:
        action = 'Extract audio from'
    elif body.audio_codec == REMOVE_AUDIO:
        action = 'Remove audio from'
    elif not body.video_codec and not body.audio_codec:
        action = 'Remux'
    else:
        action = 'Transcode'
    job_id = transcode_video_job.enqueue(
        description=f'{action} {video.video_path.name}',
        file_group_id=file_group_id,
        video_codec=body.video_codec,
        audio_codec=body.audio_codec,
        container=body.container,
        fragmented=body.fragmented,
    )
    return json_response({'job_id': job_id})


@video_bp.post('/<file_group_id:int>/captions')
@openapi.description('Queue a Job which has the Worker transcribe the Video with Whisper, and writes its captions.')
@openapi.body({'application/json': schema.VideoCaptionsRequest})
@openapi.response(HTTPStatus.OK, schema.VideoTranscodeResponse)
@openapi.response(HTTPStatus.BAD_REQUEST, JSONErrorResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
@validate(schema.VideoCaptionsRequest)
@wrol_mode_check
async def video_generate_captions(request: Request, file_group_id: int, body: schema.VideoCaptionsRequest):
    # Raises WorkerNotConfigured (400) before anything is queued.
    get_worker_url()
    language = (body.language or '').strip().lower() or None
    if language and not LANGUAGE_PATTERN.fullmatch(language):
        raise InvalidJob(f'Not a language code: {body.language}')
    # Raises UnknownVideo (404) before anything is queued.
    video = lib.get_video(request.ctx.session, file_group_id)
    if video.caption_paths:
        raise InvalidJob(f'{video.video_path.name} already has captions')
    if find_active_job('generate_video_captions', file_group_id=file_group_id):
        raise InvalidJob(f'Captions are already being generated for {video.video_path.name}')
    job_id = generate_video_captions_job.enqueue(
        description=f'Generate captions for {video.video_path.name}',
        file_group_id=file_group_id,
        language=language,
    )
    return json_response({'job_id': job_id})


@video_bp.get('/<file_group_id:int>/keyframe')
@openapi.description('The keyframe at or before a position: where a trim which removes the start will begin.')
@openapi.parameter('seconds', float, required=True)
@openapi.response(HTTPStatus.OK, schema.VideoKeyframeResponse)
@openapi.response(HTTPStatus.BAD_REQUEST, JSONErrorResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
async def video_keyframe(request: Request, file_group_id: int):
    try:
        seconds = float(request.args.get('seconds'))
    except (TypeError, ValueError):
        raise ValidationError('seconds must be a number')
    if not (seconds >= 0):
        raise ValidationError('seconds must not be negative')
    video = lib.get_video(request.ctx.session, file_group_id)
    video_path = video.video_path
    if not video_path or not video_path.is_file():
        raise UnknownVideo(f'Video file does not exist: {video_path}')
    return json_response({'seconds': await find_keyframe(video_path, seconds)})


@video_bp.post('/<file_group_id:int>/trim')
@openapi.description('Queue a Job which removes the start (from a keyframe) or the end of the Video, '
                     'without re-encoding it.')
@openapi.body({'application/json': schema.VideoTrimRequest})
@openapi.response(HTTPStatus.OK, schema.VideoTrimResponse)
@openapi.response(HTTPStatus.BAD_REQUEST, JSONErrorResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
@validate(schema.VideoTrimRequest)
@wrol_mode_check
async def video_trim(request: Request, file_group_id: int, body: schema.VideoTrimRequest):
    try:
        validate_trim_request(body.start, body.end)
        # Raises UnknownVideo (404) before anything is queued.
        video = lib.get_video(request.ctx.session, file_group_id)
        video_path = video.video_path
        if not video_path or not video_path.is_file():
            raise UnknownVideo(f'Video file does not exist: {video_path}')
        # A trim which can only fail is refused here, not queued to fail as a Job.
        validate_trim_request(body.start, body.end, video.file_group.length)
        if body.start is not None:
            await find_trim_start(video_path, body.start)
    except ValueError as e:
        raise InvalidJob(str(e))
    part = 'start' if body.start is not None else 'end'
    job_id = trim_video_job.enqueue(
        description=f'Trim the {part} of {video.video_path.name}',
        file_group_id=file_group_id,
        start=body.start,
        end=body.end,
    )
    return json_response({'job_id': job_id})


@video_bp.post('/search')
@openapi.definition(
    summary='Search Video titles and captions',
    body=schema.VideoSearchRequest,
)
@openapi.response(HTTPStatus.OK, schema.VideoSearchResponse)
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
@validate(schema.VideoSearchRequest)
async def search_videos(request: Request, body: schema.VideoSearchRequest):
    if body.order_by not in lib.VIDEO_ORDERS:
        raise InvalidOrderBy('Invalid order by')

    # Synchronous SQLite query; keep it off the event loop.
    file_groups, videos_total = await asyncio.to_thread(
        lib.search_videos,
        request.ctx.session,
        body.search_str,
        body.offset,
        body.limit,
        body.channel_id,
        body.order_by,
        body.tag_names,
        body.headline,
        body.censored,
        body.deep,
        body.any_tag,
    )

    ret = {'file_groups': list(file_groups), 'totals': {'file_groups': videos_total}}
    return json_response(ret)


