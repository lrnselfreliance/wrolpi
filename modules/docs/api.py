import asyncio
from http import HTTPStatus

from sanic import Request, Blueprint
from sanic_ext import validate
from sanic_ext.extensions.openapi import openapi

from wrolpi.api_utils import get_error_json, json_response
from wrolpi.common import logger, api_param_limiter
from wrolpi.errors import ValidationError
from wrolpi.schema import JSONErrorResponse
from . import schema
from .errors import UnknownDoc
from .lib import get_statistics, _doc_response, _get_doc, _search_docs, get_doc_outline, read_doc_sections, \
    search_doc_sections, DOC_SECTIONS_DEFAULT_SIZE

NAME = 'docs'

docs_bp = Blueprint('Docs', '/api/docs')

logger = logger.getChild(__name__)


@docs_bp.get('/statistics')
@openapi.response(HTTPStatus.OK, schema.DocStatisticsResponse)
async def statistics(request: Request):
    ret = get_statistics(request.ctx.session)
    return json_response(ret, HTTPStatus.OK)


@docs_bp.get('/<file_group_id:int>')
@openapi.description('Get a doc by FileGroup ID')
@openapi.response(HTTPStatus.NOT_FOUND, JSONErrorResponse)
async def get_doc(request: Request, file_group_id: int):
    session = request.ctx.session
    skip_viewed = request.args.get('skip_viewed', '').lower() == 'true'
    try:
        doc = _get_doc(session, file_group_id, skip_viewed=True)
    except UnknownDoc as exc:
        # A stale link is expected. The global exception handler logs every error.
        return json_response(get_error_json(exc), exc.status_code)
    response = _doc_response(doc)
    if not skip_viewed:
        # Marking the doc viewed is a write; it must not upgrade the read above (see `RequestDB.write`).
        with request.ctx.db.write():
            response['file_group']['viewed'] = doc.file_group.set_viewed()
    return json_response(response)


doc_limit_limiter = api_param_limiter(100)


@docs_bp.post('/search')
@openapi.definition(
    summary='Search docs with filtering',
    body=schema.DocSearchRequest,
)
@openapi.response(HTTPStatus.OK, schema.DocSearchResponse)
@validate(schema.DocSearchRequest)
async def search_docs(request: Request, body: schema.DocSearchRequest):
    limit = doc_limit_limiter(body.limit)
    offset = body.offset or 0
    file_groups, total = await asyncio.to_thread(
        _search_docs,
        request.ctx.session,
        search_str=body.search_str,
        author=body.author,
        subject=body.subject,
        language=body.language,
        mimetype=body.mimetype,
        limit=limit,
        offset=offset,
        order_by=body.order_by,
        tag_names=body.tag_names,
        deep=body.deep,
        any_tag=body.any_tag,
    )
    ret = dict(file_groups=file_groups, totals=dict(file_groups=total))
    return json_response(ret)


@docs_bp.get('/<file_group_id:int>/sections')
@openapi.description('The sections (EPUB chapters, PDF pages) of a doc with their sizes, without their text')
@openapi.response(HTTPStatus.OK, schema.DocSectionsOutlineResponse)
@openapi.response(HTTPStatus.BAD_REQUEST, JSONErrorResponse)
async def get_doc_sections(request: Request, file_group_id: int):
    outline = await asyncio.to_thread(get_doc_outline, request.ctx.session, file_group_id)
    return json_response(outline)


@docs_bp.get('/<file_group_id:int>/sections/<ordinal:int>')
@openapi.description('The text of the sections of a doc, starting at an ordinal; as many whole sections as fit in'
                     ' max_size characters')
@openapi.parameter('max_size', int, description='The most characters to return; one section is always returned')
@openapi.response(HTTPStatus.OK, schema.DocSectionsReadResponse)
@openapi.response(HTTPStatus.BAD_REQUEST, JSONErrorResponse)
async def read_doc_sections_(request: Request, file_group_id: int, ordinal: int):
    try:
        max_size = int(request.args.get('max_size', DOC_SECTIONS_DEFAULT_SIZE))
    except ValueError:
        raise ValidationError('max_size must be an integer')
    ret = await asyncio.to_thread(read_doc_sections, request.ctx.session, file_group_id, ordinal, max_size)
    return json_response(ret)


@docs_bp.post('/<file_group_id:int>/sections/search')
@openapi.definition(
    summary='Search the text of one doc for its matching sections, and the passages of each which match',
    body=schema.DocSectionSearchRequest,
)
@openapi.response(HTTPStatus.OK, schema.DocSectionSearchResponse)
@openapi.response(HTTPStatus.BAD_REQUEST, JSONErrorResponse)
@validate(schema.DocSectionSearchRequest)
async def search_doc_sections_(request: Request, file_group_id: int, body: schema.DocSectionSearchRequest):
    sections, total = await asyncio.to_thread(
        search_doc_sections,
        request.ctx.session,
        file_group_id,
        body.search_str,
        limit=doc_limit_limiter(body.limit),
        offset=max(body.offset or 0, 0),
        matches_limit=body.matches_limit,
    )
    return json_response(dict(sections=sections, totals=dict(sections=total)))
