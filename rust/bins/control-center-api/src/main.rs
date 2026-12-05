//! Standalone control center API server for demos

mod api;

use std::net::SocketAddr;

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt().with_target(false).init();

    let listen: SocketAddr = "127.0.0.1:8080"
        .parse()
        .expect("Invalid address");

    let app = api::create_api_router().await;

    let listener = tokio::net::TcpListener::bind(listen)
        .await
        .expect("Failed to bind");

    tracing::info!("🏭 Vinzavod Control Center API listening on http://{}", listen);

    axum::serve(listener, app)
        .await
        .expect("Server error");
}
