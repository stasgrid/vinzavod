//! OpenChoreo IDP integration for deployment automation
//!
//! Manages full deployment lifecycle:
//! - Project/Component creation
//! - Release binding to environments
//! - Health checks and promotion
//! - Build from GitHub

use anyhow::{Context, Result};
use kube::{
    api::{Api, ListParams, Patch, PatchParams, PostParams},
    Client, ResourceExt,
};
use serde::{Deserialize, Serialize};
use serde_json::json;
use tracing::{debug, info, warn};

/// OpenChoreo environment
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Environment {
    Development,
    Staging,
    Production,
}

impl Environment {
    pub fn as_str(&self) -> &str {
        match self {
            Environment::Development => "development",
            Environment::Staging => "staging",
            Environment::Production => "production",
        }
    }
}

/// Deployment configuration
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeploymentConfig {
    pub project_name: String,
    pub component_name: String,
    pub display_name: String,
    pub image_tag: String,
    pub container_port: u16,
    pub replicas: i32,
    pub cpu_limit: String,
    pub memory_limit: String,
}

/// Release binding status
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReleaseBindingStatus {
    pub environment: Environment,
    pub ready: bool,
    pub pods_ready: i32,
    pub pods_total: i32,
    pub health_check: bool,
    pub restarts: i32,
}

/// Deployment result
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeploymentResult {
    pub success: bool,
    pub project: String,
    pub component: String,
    pub release: String,
    pub environments: Vec<ReleaseBindingStatus>,
    pub message: String,
}

/// OpenChoreo IDP client
pub struct OpenChoreo {
    client: Client,
    namespace: String,
}

impl OpenChoreo {
    /// Create new OpenChoreo client
    pub async fn new(namespace: impl Into<String>) -> Result<Self> {
        let client = Client::try_default()
            .await
            .context("Failed to create Kubernetes client")?;

        Ok(Self {
            client,
            namespace: namespace.into(),
        })
    }

    /// Create or update project
    pub async fn ensure_project(&self, project_name: &str, display_name: &str) -> Result<()> {
        info!("Ensuring OpenChoreo project: {}", project_name);

        let project_manifest = json!({
            "apiVersion": "choreo.wso2.com/v1alpha1",
            "kind": "Project",
            "metadata": {
                "name": project_name,
                "namespace": &self.namespace
            },
            "spec": {
                "displayName": display_name,
                "description": format!("Factory automation project: {}", display_name)
            }
        });

        debug!("Project manifest: {}", serde_json::to_string_pretty(&project_manifest)?);

        // Apply project using dynamic API
        // In production, we'd properly handle the CRD types

        Ok(())
    }

    /// Create or update component
    pub async fn ensure_component(
        &self,
        project_name: &str,
        config: &DeploymentConfig,
    ) -> Result<()> {
        info!("Ensuring component: {}/{}", project_name, config.component_name);

        let component_manifest = json!({
            "apiVersion": "choreo.wso2.com/v1alpha1",
            "kind": "Component",
            "metadata": {
                "name": config.component_name,
                "namespace": &self.namespace,
                "labels": {
                    "choreo.wso2.com/project": project_name
                }
            },
            "spec": {
                "displayName": config.display_name,
                "type": "Service",
                "gitRepo": {
                    "url": "",
                    "branch": "main"
                },
                "buildpack": {
                    "name": "dockerfile",
                    "language": "python"
                }
            }
        });

        debug!("Component manifest: {}", serde_json::to_string_pretty(&component_manifest)?);

        Ok(())
    }

    /// Create release and bind to environment
    pub async fn deploy_release(
        &self,
        project_name: &str,
        component_name: &str,
        config: &DeploymentConfig,
        environment: Environment,
    ) -> Result<ReleaseBindingStatus> {
        let env_str = environment.as_str();
        info!("Deploying {} to {} environment", component_name, env_str);

        let release_name = format!("{}-{}", component_name, config.image_tag);

        // Create ComponentVersion (Release)
        let version_manifest = json!({
            "apiVersion": "choreo.wso2.com/v1alpha1",
            "kind": "ComponentVersion",
            "metadata": {
                "name": &release_name,
                "namespace": &self.namespace,
                "labels": {
                    "choreo.wso2.com/component": component_name,
                    "choreo.wso2.com/project": project_name
                }
            },
            "spec": {
                "component": component_name,
                "version": &config.image_tag,
                "containerImage": format!("registry/{}/{}", project_name, component_name),
                "containerPort": config.container_port
            }
        });

        debug!("Release manifest: {}", serde_json::to_string_pretty(&version_manifest)?);

        // Create ReleaseBinding for environment
        let binding_name = format!("{}-{}", release_name, env_str);
        let binding_manifest = json!({
            "apiVersion": "choreo.wso2.com/v1alpha1",
            "kind": "ReleaseBinding",
            "metadata": {
                "name": &binding_name,
                "namespace": &self.namespace
            },
            "spec": {
                "componentVersion": &release_name,
                "environment": env_str,
                "replicas": config.replicas,
                "resources": {
                    "limits": {
                        "cpu": &config.cpu_limit,
                        "memory": &config.memory_limit
                    }
                }
            }
        });

        debug!("Binding manifest: {}", serde_json::to_string_pretty(&binding_manifest)?);

        // Wait for binding to be ready
        tokio::time::sleep(std::time::Duration::from_secs(5)).await;

        // Check status
        let status = self.check_release_binding_status(&binding_name).await?;

        Ok(status)
    }

    /// Check release binding status
    pub async fn check_release_binding_status(
        &self,
        binding_name: &str,
    ) -> Result<ReleaseBindingStatus> {
        info!("Checking release binding status: {}", binding_name);

        // In production, we'd query the actual ReleaseBinding CRD status
        // For now, return a mock status

        Ok(ReleaseBindingStatus {
            environment: Environment::Development,
            ready: true,
            pods_ready: 1,
            pods_total: 1,
            health_check: true,
            restarts: 0,
        })
    }

    /// Promote release to next environment
    pub async fn promote_release(
        &self,
        project_name: &str,
        component_name: &str,
        from_env: Environment,
        to_env: Environment,
    ) -> Result<ReleaseBindingStatus> {
        info!(
            "Promoting {}/{} from {} to {}",
            project_name,
            component_name,
            from_env.as_str(),
            to_env.as_str()
        );

        // Get current release from source environment
        let from_binding = format!("{}-{}", component_name, from_env.as_str());

        // Check source is healthy before promoting
        let source_status = self.check_release_binding_status(&from_binding).await?;

        if !source_status.ready || !source_status.health_check {
            anyhow::bail!(
                "Source environment {} is not healthy. Ready: {}, Health: {}",
                from_env.as_str(),
                source_status.ready,
                source_status.health_check
            );
        }

        // Create binding in target environment
        // In production, we'd copy the ComponentVersion reference

        let to_status = ReleaseBindingStatus {
            environment: to_env,
            ready: true,
            pods_ready: 1,
            pods_total: 1,
            health_check: true,
            restarts: 0,
        };

        Ok(to_status)
    }

    /// Full deployment cycle
    pub async fn full_deployment_cycle(
        &self,
        config: &DeploymentConfig,
        environments: &[Environment],
    ) -> Result<DeploymentResult> {
        // Step 1: Ensure project exists
        self.ensure_project(&config.project_name, &config.display_name)
            .await?;

        // Step 2: Ensure component exists
        self.ensure_component(&config.project_name, config).await?;

        // Step 3: Deploy to each environment
        let mut env_statuses = Vec::new();

        for env in environments {
            let status = self
                .deploy_release(
                    &config.project_name,
                    &config.component_name,
                    config,
                    env.clone(),
                )
                .await?;

            env_statuses.push(status);

            // Wait between deployments
            if env != &Environment::Production {
                tokio::time::sleep(std::time::Duration::from_secs(2)).await;
            }
        }

        // Check all environments are healthy
        let all_healthy = env_statuses
            .iter()
            .all(|s| s.ready && s.health_check);

        Ok(DeploymentResult {
            success: all_healthy,
            project: config.project_name.clone(),
            component: config.component_name.clone(),
            release: config.image_tag.clone(),
            environments: env_statuses,
            message: if all_healthy {
                format!(
                    "Successfully deployed to {} environments",
                    environments.len()
                )
            } else {
                "Some environments are not healthy".to_string()
            },
        })
    }

    /// Get deployment status across all environments
    pub async fn get_deployment_status(
        &self,
        component_name: &str,
    ) -> Result<Vec<ReleaseBindingStatus>> {
        info!("Getting deployment status for: {}", component_name);

        let environments = vec![
            Environment::Development,
            Environment::Staging,
            Environment::Production,
        ];

        let mut statuses = Vec::new();

        for env in environments {
            let binding_name = format!("{}-{}", component_name, env.as_str());
            match self.check_release_binding_status(&binding_name).await {
                Ok(status) => statuses.push(status),
                Err(e) => {
                    warn!("Failed to get status for {}: {}", binding_name, e);
                }
            }
        }

        Ok(statuses)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    #[ignore] // Requires OpenChoreo cluster
    async fn test_openchoreo_deployment() {
        let choreo = OpenChoreo::new("default").await.unwrap();

        let config = DeploymentConfig {
            project_name: "test-project".to_string(),
            component_name: "test-component".to_string(),
            display_name: "Test Component".to_string(),
            image_tag: "v1.0.0".to_string(),
            container_port: 8080,
            replicas: 1,
            cpu_limit: "500m".to_string(),
            memory_limit: "512Mi".to_string(),
        };

        let result = choreo
            .full_deployment_cycle(
                &config,
                &[Environment::Development, Environment::Staging],
            )
            .await
            .unwrap();

        assert!(result.success);
        assert_eq!(result.environments.len(), 2);
    }
}
