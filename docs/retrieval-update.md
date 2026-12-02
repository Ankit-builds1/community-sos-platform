# First-aid retrieval update

## Work item for Jira

**Story**  As a maintainer, I want to store guide embeddings in PostgreSQL and verify the same best guide is returned for the recorded multilingual queries.

**Acceptance criteria**  Rebuilding the corpus removes retired guides. Two matching pieces of one guide produce one result. A failed refresh preserves the last published dataset. The recorded raw and rewritten queries produce the same top guide in both backends. Track the SOS alert workflow independently.

## Implementation and release note for Confluence

The Django app accepts FIRSTAID_VECTOR_BACKEND=numpy (default) or pgvector. The PostgreSQL implementation stores complete guides as JSON and indexed pieces as 384-dimensional vectors. It computes exact cosine distance, groups by parent, and orders distinct guides by their best piece. Rebuilds publish in one transaction. The database build account needs permission to create the vector extension and the two index tables or an administrator must provision the extension. The existing Docker Compose PostgreSQL image includes the extension.

### Staging verification

Use a disposable PostgreSQL database with the project's dependencies installed. Set DATABASE_URL to that database. Use the same corpus and embedding model for both index builds. The app loads a local .env with override enabled, so ensure its configuration agrees with these values.

1. Set FIRSTAID_VECTOR_BACKEND=numpy and run `python manage.py build_firstaid_index`.
2. Set FIRSTAID_VECTOR_BACKEND=pgvector and run the same command.
3. Run `python manage.py check_firstaid_backends` to replay both stored query sets without a query-rewriter API call. Run `python manage.py test` and review the PostgreSQL integration result.
4. Run `python -m unittest discover -s examples/soap_catalog -v`. The separate SOAP 1.1 example uses the checked-in WSDL and serves guide titles on loopback. It does not access incidents or residents.
5. Record the commit, actual test results and review decision on the work item. After review, publish release notes with the actual deployment date. To roll back search, select numpy and restore the local index before restarting the app.

Production rollout and release approval are pending. The SOAP catalog is a development example.
