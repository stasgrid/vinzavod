"""Atomic, expiring OIDC transactions and revocable opaque PostgreSQL sessions."""
import hashlib

from psycopg.types.json import Jsonb


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class IdentityStore:
    def __init__(self, pool):
        self.pool = pool
        with pool.connection() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS identity_transactions (
                state TEXT PRIMARY KEY, binding TEXT NOT NULL, nonce TEXT NOT NULL,
                verifier TEXT NOT NULL, return_to TEXT NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL DEFAULT now() + interval '10 minutes')''')
            conn.execute('CREATE INDEX IF NOT EXISTS identity_transaction_expiry ON identity_transactions(expires_at)')
            conn.execute('''CREATE TABLE IF NOT EXISTS identity_sessions (
                identifier TEXT PRIMARY KEY, principal JSONB NOT NULL, logout_token TEXT NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL DEFAULT now() + interval '8 hours',
                last_seen TIMESTAMPTZ NOT NULL DEFAULT now())''')
            conn.execute('CREATE INDEX IF NOT EXISTS identity_session_expiry ON identity_sessions(expires_at)')
            conn.execute("CREATE INDEX IF NOT EXISTS identity_session_subject ON identity_sessions((principal->>'id'))")

    def begin(self, state, binding, nonce, verifier, return_to):
        with self.pool.connection() as conn:
            conn.execute('DELETE FROM identity_transactions WHERE expires_at <= now()')
            conn.execute("DELETE FROM identity_sessions WHERE expires_at <= now() OR last_seen <= now() - interval '30 minutes'")
            conn.execute('INSERT INTO identity_transactions(state,binding,nonce,verifier,return_to) VALUES (%s,%s,%s,%s,%s)',
                         (digest(state), digest(binding), nonce, verifier, return_to))

    def consume(self, state, binding):
        with self.pool.connection() as conn:
            return conn.execute('''DELETE FROM identity_transactions
                WHERE state=%s AND binding=%s AND expires_at>now() RETURNING *''',
                                (digest(state), digest(binding))).fetchone()

    def create(self, identifier, principal, logout_token):
        with self.pool.connection() as conn:
            conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (principal['id'],))
            conn.execute("DELETE FROM identity_sessions WHERE principal->>'id'=%s", (principal['id'],))
            conn.execute('INSERT INTO identity_sessions(identifier,principal,logout_token) VALUES (%s,%s,%s)',
                         (digest(identifier), Jsonb(principal), logout_token))

    def get(self, identifier):
        with self.pool.connection() as conn:
            return conn.execute('''UPDATE identity_sessions SET last_seen=now()
                WHERE identifier=%s AND expires_at>now() AND last_seen>now()-interval '30 minutes'
                RETURNING principal,logout_token''', (digest(identifier),)).fetchone()

    def revoke(self, identifier):
        with self.pool.connection() as conn:
            return conn.execute('DELETE FROM identity_sessions WHERE identifier=%s RETURNING logout_token',
                                (digest(identifier),)).fetchone()
