"""
Schemas of the OAuth authorization server.
"""

from pydantic import BaseModel, Field


class AuthorizeQuery(BaseModel):
    """Leave missing values to the OAuth service so it can choose an error page or a redirect."""

    response_type: str = Field("", description="Must be `code`")
    client_id: str = Field(
        "", description="A pre-registered client ID, or the https URL of a Client ID Metadata Document"
    )
    redirect_uri: str = Field("", description="One of the client's registered redirect URIs")
    code_challenge: str = Field("", description="PKCE code challenge (S256)")
    code_challenge_method: str = Field("", description="Must be `S256`")
    state: str = Field("", description="Opaque value returned to the client unchanged")
    scope: str = Field("", description="`mcp`, the only scope; it is also the default")
    resource: str = Field("", description="The MCP endpoint's URL; it is also the default")


class ProtectedResourceMetadata(BaseModel):
    """OAuth 2.0 Protected Resource Metadata (RFC 9728) of the MCP endpoint."""

    resource: str = Field(description="The resource identifier: the URL of the MCP endpoint")
    authorization_servers: list[str] = Field(description="Issuers of the authorization servers that grant access")
    scopes_supported: list[str] = Field(description="Scopes the resource understands")
    bearer_methods_supported: list[str] = Field(description="How an access token is presented")


class AuthorizationServerMetadata(BaseModel):
    """OAuth 2.0 Authorization Server Metadata (RFC 8414)."""

    issuer: str = Field(description="The authorization server's identifier: the public base URL of this API")
    authorization_endpoint: str = Field(description="Where a client sends the user's browser")
    token_endpoint: str = Field(description="Where a client trades a code or a refresh token for tokens")
    response_types_supported: list[str] = Field(description="Supported response types")
    grant_types_supported: list[str] = Field(description="Supported grant types")
    code_challenge_methods_supported: list[str] = Field(description="Supported PKCE methods")
    token_endpoint_auth_methods_supported: list[str] = Field(
        description="How clients authenticate at the token endpoint: not at all, they are public"
    )
    scopes_supported: list[str] = Field(description="Scopes that can be granted")
    authorization_response_iss_parameter_supported: bool = Field(
        description="Whether authorization responses carry the issuer (RFC 9207)"
    )
    client_id_metadata_document_supported: bool = Field(
        description="Whether a client may identify itself with a Client ID Metadata Document"
    )


class OAuthTokenResponse(BaseModel):
    """Successful token response (RFC 6749, section 5.1)."""

    access_token: str = Field(description="Access token for the MCP endpoint")
    token_type: str = Field(description="Always Bearer")
    expires_in: int = Field(description="Access token lifetime in seconds")
    refresh_token: str = Field(description="Single-use refresh token of the grant")
    scope: str = Field(description="The granted scope")


class OAuthErrorResponse(BaseModel):
    """Token endpoint error (RFC 6749, section 5.2)."""

    error: str = Field(description="Error code, e.g. invalid_grant")
    error_description: str = Field(description="Developer-facing explanation, in English")
