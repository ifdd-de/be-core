"""``/names``: the names of objects by their ``@id``, for references from other backends."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from .. import repository, schemas
from ..auth.oidc import names_read_auth
from ..db import get_db
from ..helper import utc_now
from ..openapi import error_responses

router = APIRouter(tags=["names"])


@router.post(
    "/names",
    response_model=list[schemas.Name],
    summary="The names of objects by @id",
    responses=error_responses(401, 403, 422),
)
async def names(
    response: Response,
    req_body: schemas.NameRequest,
    token_data: dict = Depends(names_read_auth()),
    session: AsyncSession = Depends(get_db, scope="function"),
):
    """Answer `@id` and `objName` of the objects asked for, and nothing else.

    Another backend may refer to objects of this one. Its UI asks here how
    they are called. The names role is enough and opens no other endpoint, so
    that UI never holds a token that could read documents. There is no list
    and no search: a client learns names only for ids it already knows.

    Names come from the base and aspect contexts. Unknown ids and objects
    without a name are left out, so the answer does not tell them apart.
    """
    response.headers["Cache-Control"] = "no-store"
    found = await repository.names_of(session, utc_now(), req_body.ids)
    return [schemas.Name(id=node_id, objName=name) for node_id, name in found.items()]
