"""PostgreSQL persistence; document and vectors commit atomically."""
import hashlib
import uuid

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.errors import UniqueViolation
from psycopg_pool import ConnectionPool


class Store:
    def __init__(self, url):
        self.url = url
        self._job_connections = {}
        self.pool = ConnectionPool(url, min_size=1, max_size=5, open=False,
                                   kwargs={'row_factory': dict_row}, configure=self._configure)

    @staticmethod
    def _configure(conn):
        register_vector(conn)
        conn.commit()

    def open(self):
        self.pool.open(wait=True, timeout=15)
        with self.pool.connection() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS documents (
                id UUID PRIMARY KEY, digest TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL, filename TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now())''')
            conn.execute('''CREATE TABLE IF NOT EXISTS chunks (
                id BIGSERIAL PRIMARY KEY, document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL, body TEXT NOT NULL, embedding vector(1024) NOT NULL)''')

            conn.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id UUID PRIMARY KEY, status TEXT NOT NULL, seed BIGINT NOT NULL, n_estimators INTEGER NOT NULL,
                run_id TEXT, error TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())''')
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_training_job ON jobs ((1)) WHERE status IN ('queued','running')")
        self._recover_interrupted_jobs()

    def ready(self):
        with self.pool.connection() as conn:
            conn.execute('SELECT 1')

    def _training_connection(self):
        # A session lock covers queued and running work, including rolling-update
        # overlap. PostgreSQL releases it when the owning app process dies.
        conn = psycopg.connect(self.url, autocommit=True)
        try:
            acquired = conn.execute("SELECT pg_try_advisory_lock('jobs'::regclass::oid::bigint)").fetchone()[0]
            if acquired:
                return conn
        except Exception:
            conn.close()
            raise
        conn.close()
        return None

    @staticmethod
    def _fail_interrupted_jobs(conn):
        conn.execute("UPDATE jobs SET status='failed',error='Training interrupted; retry the job',updated_at=now() "
                     "WHERE status IN ('queued','running')")

    def _recover_interrupted_jobs(self):
        conn = self._training_connection()
        if conn is not None:
            try:
                self._fail_interrupted_jobs(conn)
            finally:
                conn.close()

    def create_job(self, seed, n_estimators):
        conn = self._training_connection()
        if conn is None:
            return None
        identifier = str(uuid.uuid4())
        try:
            self._fail_interrupted_jobs(conn)
            conn.execute('INSERT INTO jobs(id,status,seed,n_estimators) VALUES (%s,%s,%s,%s)',
                         (identifier, 'queued', seed, n_estimators))
        except UniqueViolation:
            conn.close()
            return None
        except Exception:
            conn.close()
            raise
        self._job_connections[identifier] = conn
        return identifier

    def update_job(self, identifier, status, run_id=None, error=None):
        # Use the owning session: a disconnected old worker cannot overwrite
        # a result after another process has recovered its interrupted job.
        conn = self._job_connections[identifier]
        try:
            conn.execute('UPDATE jobs SET status=%s,run_id=%s,error=%s,updated_at=now() WHERE id=%s',
                         (status, run_id, error, identifier))
        finally:
            if status in ('succeeded', 'failed'):
                self._job_connections.pop(identifier).close()

    def job(self, identifier):
        try:
            identifier = uuid.UUID(identifier)
        except ValueError:
            return None
        self._recover_interrupted_jobs()
        with self.pool.connection() as conn:
            return conn.execute('SELECT id::text AS job_id,status,run_id,error FROM jobs WHERE id=%s', (identifier,)).fetchone()

    def close(self):
        for conn in self._job_connections.values():
            conn.close()
        self._job_connections.clear()
        self.pool.close()

    def documents(self):
        with self.pool.connection() as conn:
            rows = conn.execute('''SELECT d.id::text, d.title, d.filename, d.created_at::text, count(c.id)::int AS chunk_count
                FROM documents d LEFT JOIN chunks c ON c.document_id=d.id GROUP BY d.id ORDER BY d.created_at DESC''').fetchall()
        return rows

    def find_digest(self, digest):
        with self.pool.connection() as conn:
            row = conn.execute('SELECT id::text FROM documents WHERE digest=%s', (digest,)).fetchone()
        return next((d for d in self.documents() if row and d['id'] == row['id']), None)

    def save_document(self, text, filename, title, chunks, embeddings):
        digest = hashlib.sha256(text.encode()).hexdigest()
        identifier = str(uuid.uuid4())
        with self.pool.connection() as conn:
            # The conflict branch also makes concurrent identical uploads idempotent.
            row = conn.execute('''INSERT INTO documents(id,digest,title,filename) VALUES (%s,%s,%s,%s)
                ON CONFLICT(digest) DO NOTHING RETURNING id''', (identifier, digest, title, filename)).fetchone()
            if row:
                for ordinal, (body, vector) in enumerate(zip(chunks, embeddings, strict=True)):
                    conn.execute('INSERT INTO chunks(document_id,ordinal,body,embedding) VALUES (%s,%s,%s,%s)',
                                 (identifier, ordinal, body, vector))
        return self.find_digest(digest)

    def delete_document(self, identifier):
        try:
            identifier = uuid.UUID(identifier)
        except ValueError:
            return False
        with self.pool.connection() as conn:
            return conn.execute('DELETE FROM documents WHERE id=%s RETURNING id', (identifier,)).fetchone() is not None

    def search(self, vector, top_k):
        with self.pool.connection() as conn:
            return conn.execute('''SELECT d.id::text AS document_id,d.title,c.body AS excerpt,
                1 - (c.embedding <=> %s::vector) AS score
                FROM chunks c JOIN documents d ON d.id=c.document_id
                ORDER BY c.embedding <=> %s::vector LIMIT %s''', (vector, vector, top_k)).fetchall()
