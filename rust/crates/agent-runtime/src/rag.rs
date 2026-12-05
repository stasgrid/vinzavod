//! RAG (Retrieval-Augmented Generation) для контрольного центра
//!
//! Использует PGVector для semantic search по контексту агентов

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use sqlx::{PgPool, postgres::PgPoolOptions};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RagDocument {
    pub doc_id: String,
    pub title: String,
    pub content: String,
    pub metadata: serde_json::Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RagQuery {
    pub query: String,
    pub top_k: usize,
    pub min_score: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RagResult {
    pub doc_id: String,
    pub title: String,
    pub content: String,
    pub score: f32,
    pub metadata: serde_json::Value,
}

/// RAG система с PGVector
pub struct RagSystem {
    pool: PgPool,
    embedding_model: String,
}

impl RagSystem {
    /// Подключиться к Postgres с PGVector
    pub async fn new(database_url: &str) -> Result<Self> {
        let pool = PgPoolOptions::new()
            .max_connections(5)
            .connect(database_url)
            .await
            .context("Failed to connect to Postgres")?;

        Ok(Self {
            pool,
            embedding_model: "text-embedding-3-small".to_string(),
        })
    }

    /// Добавить документ в RAG
    pub async fn add_document(&self, doc: &RagDocument) -> Result<()> {
        // В продакшене здесь вызов OpenAI/Codex для получения embedding
        // Для демо используем заглушку
        let embedding = vec![0.0_f32; 1536];

        sqlx::query!(
            r#"
            INSERT INTO rag_documents (doc_id, title, content, embedding, metadata)
            VALUES ($1, $2, $3, $4::vector, $5)
            ON CONFLICT (doc_id) DO UPDATE
            SET title = $2, content = $3, embedding = $4::vector, metadata = $5
            "#,
            doc.doc_id,
            doc.title,
            doc.content,
            embedding.as_slice(),
            doc.metadata
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    /// Semantic search по контексту
    pub async fn search(&self, query: &RagQuery) -> Result<Vec<RagResult>> {
        // В продакшене: получить embedding для query
        let query_embedding = vec![0.0_f32; 1536];

        let results = sqlx::query!(
            r#"
            SELECT
                doc_id,
                title,
                content,
                metadata,
                1 - (embedding <=> $1::vector) as score
            FROM rag_documents
            WHERE 1 - (embedding <=> $1::vector) > $2
            ORDER BY embedding <=> $1::vector
            LIMIT $3
            "#,
            query_embedding.as_slice(),
            query.min_score,
            query.top_k as i64
        )
        .fetch_all(&self.pool)
        .await?;

        Ok(results
            .into_iter()
            .map(|row| RagResult {
                doc_id: row.doc_id,
                title: row.title,
                content: row.content,
                score: row.score.unwrap_or(0.0),
                metadata: row.metadata,
            })
            .collect())
    }

    /// Сохранить контекст агента
    pub async fn save_agent_context(
        &self,
        task_id: &str,
        agent_role: &str,
        content: &str,
        metadata: serde_json::Value,
    ) -> Result<()> {
        let embedding = vec![0.0_f32; 1536];

        sqlx::query!(
            r#"
            INSERT INTO agent_contexts (task_id, agent_role, content, embedding, metadata)
            VALUES ($1, $2, $3, $4::vector, $5)
            "#,
            task_id,
            agent_role,
            content,
            embedding.as_slice(),
            metadata
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    /// Получить контекст для агента
    pub async fn get_agent_context(
        &self,
        task_id: &str,
        agent_role: &str,
    ) -> Result<Vec<String>> {
        let results = sqlx::query!(
            r#"
            SELECT content
            FROM agent_contexts
            WHERE task_id = $1 AND agent_role = $2
            ORDER BY created_at DESC
            LIMIT 10
            "#,
            task_id,
            agent_role
        )
        .fetch_all(&self.pool)
        .await?;

        Ok(results.into_iter().map(|r| r.content).collect())
    }

    /// Semantic search по контексту всех агентов
    pub async fn search_agent_contexts(
        &self,
        query: &str,
        task_id: Option<&str>,
    ) -> Result<Vec<(String, String, f32)>> {
        let query_embedding = vec![0.0_f32; 1536];

        let results = if let Some(tid) = task_id {
            sqlx::query!(
                r#"
                SELECT
                    agent_role,
                    content,
                    1 - (embedding <=> $1::vector) as score
                FROM agent_contexts
                WHERE task_id = $2
                ORDER BY embedding <=> $1::vector
                LIMIT 5
                "#,
                query_embedding.as_slice(),
                tid
            )
            .fetch_all(&self.pool)
            .await?
        } else {
            sqlx::query!(
                r#"
                SELECT
                    agent_role,
                    content,
                    1 - (embedding <=> $1::vector) as score
                FROM agent_contexts
                ORDER BY embedding <=> $1::vector
                LIMIT 5
                "#,
                query_embedding.as_slice()
            )
            .fetch_all(&self.pool)
            .await?
        };

        Ok(results
            .into_iter()
            .map(|r| (r.agent_role, r.content, r.score.unwrap_or(0.0)))
            .collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    #[ignore] // Requires Postgres with PGVector
    async fn test_rag_system() {
        let rag = RagSystem::new("postgresql://vinzavod:vinzavod123@localhost/vinzavod")
            .await
            .unwrap();

        // Add document
        let doc = RagDocument {
            doc_id: "test-001".to_string(),
            title: "Flask Auth Guide".to_string(),
            content: "How to implement JWT authentication in Flask...".to_string(),
            metadata: serde_json::json!({"category": "tutorial"}),
        };

        rag.add_document(&doc).await.unwrap();

        // Search
        let query = RagQuery {
            query: "JWT authentication Flask".to_string(),
            top_k: 5,
            min_score: 0.7,
        };

        let results = rag.search(&query).await.unwrap();
        assert!(!results.is_empty());
    }
}
