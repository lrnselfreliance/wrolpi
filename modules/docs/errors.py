from http import HTTPStatus

from wrolpi.errors import APIError


class UnknownDoc(APIError):
    code = 'UNKNOWN_DOC'
    summary = 'The document could not be found.'
    status_code = HTTPStatus.NOT_FOUND
