//! MCP client over Streamable HTTP (official Rust SDK `rmcp`): one short
//! session per operation, bearer token from the center's secrets. The server
//! address passes the center's egress policy, and every operation has a
//! deadline.

use rmcp::ServiceExt;
use rmcp::model::{CallToolRequestParams, ClientConfig};
use rmcp::transport::StreamableHttpClientTransport;
use rmcp::transport::streamable_http_client::StreamableHttpClientTransportConfig;
use serde_json::Value;

use crate::egress::Egress;

/// No MCP operation (connect, list, call) may take longer.
const DEADLINE: std::time::Duration = std::time::Duration::from_secs(60);

/// An MCP client bound to an egress policy.
#[derive(Clone, Copy, Debug)]
pub struct McpClient {
    egress: Egress,
}

/// A tool as listed by a server.
pub struct RemoteTool {
    pub name: String,
    pub description: Option<String>,
    pub schema: Value,
    /// Without readOnlyHint a tool is treated as changing something.
    pub writes: bool,
}

async fn connect(
    url: &str,
    token: Option<String>,
    egress: Egress,
) -> Result<rmcp::service::RunningService<rmcp::RoleClient, ClientConfig>, String> {
    let (_, client) = crate::egress::client(url, egress, DEADLINE).await?;
    let mut config = StreamableHttpClientTransportConfig::with_uri(url.to_owned());
    if let Some(token) = token {
        config = config.auth_header(token);
    }
    let transport = StreamableHttpClientTransport::with_client(client, config);
    ClientConfig::default()
        .serve(transport)
        .await
        .map_err(|e| format!("подключение не удалось: {e}"))
}

async fn within<T>(
    work: impl std::future::Future<Output = Result<T, String>>,
) -> Result<T, String> {
    tokio::time::timeout(DEADLINE, work)
        .await
        .unwrap_or_else(|_| Err(format!("MCP-сервер не ответил за {} с", DEADLINE.as_secs())))
}

impl McpClient {
    pub const fn new(egress: Egress) -> Self {
        McpClient { egress }
    }

    pub async fn list_tools(
        &self,
        url: &str,
        token: Option<String>,
    ) -> Result<Vec<RemoteTool>, String> {
        within(list_tools(url, token, self.egress)).await
    }

    /// Calls a tool; the structured result if any, otherwise the text content.
    pub async fn call_tool(
        &self,
        url: &str,
        token: Option<String>,
        tool: &str,
        arguments: Value,
    ) -> Result<Value, String> {
        within(call_tool(url, token, tool, arguments, self.egress)).await
    }
}

async fn list_tools(
    url: &str,
    token: Option<String>,
    egress: Egress,
) -> Result<Vec<RemoteTool>, String> {
    let client = connect(url, token, egress).await?;
    let listed = client
        .list_all_tools()
        .await
        .map_err(|e| format!("tools/list: {e}"));
    let _ = client.cancel().await;
    Ok(listed?
        .into_iter()
        .map(|tool| RemoteTool {
            name: tool.name.to_string(),
            description: tool.description.map(|d| d.to_string()),
            schema: Value::Object((*tool.input_schema).clone()),
            writes: !tool
                .annotations
                .as_ref()
                .and_then(|a| a.read_only_hint)
                .unwrap_or(false),
        })
        .collect())
}

async fn call_tool(
    url: &str,
    token: Option<String>,
    tool: &str,
    arguments: Value,
    egress: Egress,
) -> Result<Value, String> {
    let client = connect(url, token, egress).await?;
    let mut params = CallToolRequestParams::new(tool.to_owned());
    params.arguments = arguments.as_object().cloned();
    let result = client
        .call_tool(params)
        .await
        .map_err(|e| format!("tools/call: {e}"));
    let _ = client.cancel().await;
    let result = serde_json::to_value(result?).map_err(|e| e.to_string())?;
    // Results become node outputs and are stored: at most 1 MiB.
    if result.to_string().len() > 1024 * 1024 {
        return Err("ответ инструмента больше 1 МиБ".into());
    }
    let text: Vec<&str> = result["content"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|block| block["text"].as_str())
        .collect();
    if result["isError"].as_bool() == Some(true) {
        return Err(format!("инструмент вернул ошибку: {}", text.join(" ")));
    }
    Ok(match result.get("structuredContent") {
        Some(structured) if !structured.is_null() => structured.clone(),
        _ => serde_json::json!({"text": text.join("\n")}),
    })
}
