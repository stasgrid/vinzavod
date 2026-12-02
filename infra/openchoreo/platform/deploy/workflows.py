"""Native OpenChoreo training workflow backed by the actual platform image."""
from deploy.render import document


def training_workflow(image):
    return document('ClusterWorkflow', 'ml-train-evaluate', {
        'ttlAfterCompletion': '7d',
        'parameters': {'openAPIV3Schema': {'type': 'object', 'properties': {
            'seed': {'type': 'integer', 'default': 42, 'minimum': 0, 'maximum': 2147483647},
            'nEstimators': {'type': 'integer', 'default': 50, 'minimum': 10, 'maximum': 200},
        }}},
        'runTemplate': {
            'apiVersion': 'argoproj.io/v1alpha1', 'kind': 'Workflow',
            'metadata': {'name': '${metadata.workflowRunName}', 'namespace': '${metadata.namespace}'},
            'spec': {'serviceAccountName': 'workflow-sa', 'entrypoint': 'train', 'activeDeadlineSeconds': 600,
                     'securityContext': {'seccompProfile':{'type':'RuntimeDefault'}},
                     'volumes': [{'name':'temporary','emptyDir':{'sizeLimit':'512Mi'}}],
                     'arguments': {'parameters': [{'name': 'seed', 'value': '${string(parameters.seed)}'}, {'name': 'trees', 'value': '${string(parameters.nEstimators)}'}]},
                     'templates': [{'name': 'train', 'container': {
                         'image': image, 'command': ['python', '-m', 'workbench.train'],
                         'args': ['--seed', '{{workflow.parameters.seed}}', '--n-estimators', '{{workflow.parameters.trees}}'],
                         'envFrom': [{'secretRef': {'name': 'ai-training'}}],
                         'env': [{'name': 'HOME', 'value': '/tmp'}, {'name': 'OPENBLAS_NUM_THREADS', 'value': '1'}, {'name': 'OMP_NUM_THREADS', 'value': '1'}],
                         'securityContext': {'runAsUser': 10001, 'runAsNonRoot': True, 'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}, 'readOnlyRootFilesystem':True},
                         'volumeMounts': [{'name':'temporary','mountPath':'/tmp'}],
                         'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'cpu': '2', 'memory': '1Gi'}},
                     }}]},
        },
    }, namespace=None, title='Train and register an ML model', description='Reproducible held-out evaluation and MLflow registration of iris-classifier; no user-supplied code')


def training_run(name, seed=42, estimators=50):
    run = document('WorkflowRun', name, {'workflow': {'kind': 'ClusterWorkflow', 'name': 'ml-train-evaluate', 'parameters': {'seed': seed, 'nEstimators': estimators}}})
    run['metadata']['labels'] = {'openchoreo.dev/project': 'ml-lab', 'openchoreo.dev/component': 'model-serving'}
    return run
