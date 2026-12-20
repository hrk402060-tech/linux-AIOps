import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

// Existing non-store reads. Each count is an upper bound for one export in one file.
// Remove entries when migrated. No page or API module is exempt as a whole.
const exceptions = {
  // Session confirmation, navigation bootstrap and live security dialogs.
  'hooks/useCurrentUser.ts': { getCurrentUser: 1 },
  'hooks/useUserSessions.ts': { getActiveSessionsPage: 2 },
  'pages/SystemPage.tsx': { getUserAssetAccess: 1 },
  // Explicit previews and detail dialogs.
  'pages/AssetsPage.tsx': { getAssetCleanupPreview: 1 },
  'pages/CmdbPage.tsx': { getCmdbDiscoveryPreview: 1 },
  'pages/IncidentsPage.tsx': { getIncidentTimeline: 1 },
  'pages/ProbesPage.tsx': { getProbePolicy: 1, getProbeResults: 1 },
  // Dedicated session, conversation and review flows.
  'pages/TerminalPage.tsx': { getAssets: 1, getTerminalSessions: 1 },
  'pages/useOperationsConversations.ts': { getOperationsConversation: 5, getOperationsConversations: 3 },
  'pages/AIAgentPage.tsx': { getAgentWorkspace: 1 },
  // Cluster snapshot and approval flows.
  'hooks/useKubernetesOverview.ts': { getKubernetesClusters: 1, getKubernetesOverview: 1 },
  'hooks/useKubernetesResources.ts': { getKubernetesResources: 1, getKubernetesResource: 1 },
  'pages/KubernetesBackupRegistry.tsx': { listBackups: 1 },
  'pages/KubernetesChangesPage.tsx': { getKubernetesClusters: 1, getKubernetesChangeCapabilities: 1, getHelmCharts: 1 },
  'pages/KubernetesClustersPage.tsx': { getKubernetesClusters: 1 },
  'pages/KubernetesHelmApprovals.tsx': { getHelmApprovals: 1 },
  'components/AccessGate.tsx': { getIdentityOptions: 1 },
  'components/IdentityMfaGate.tsx': { getIdentityMfaStatus: 1 },
  'components/CmdbDetailPanel.tsx': { getServiceDependencies: 1 },
  'components/IncidentDetailDrawer.tsx': { getIncident: 1, getIncidentTimeline: 1, getExternalAlert: 1, getAlertTimeline: 1, getIncidentTickets: 1 },
  'components/events/ActiveEventsTab.tsx': { eventRequest: 2 },
  'components/events/AlertConnectorReceiptsModal.tsx': { getAlertConnectorReceipts: 1 },
  'components/events/AlertNotificationHistory.tsx': { getAlertNotifications: 1, getNotificationHistory: 1 },
  'components/events/AlertNotificationsTab.tsx': { getAlertNotificationConfig: 1 },
  'components/events/DiagnosticGrantForm.tsx': { getDiagnosticGrants: 1 },
  'components/events/DiagnosticGrantsTab.tsx': { getDiagnosticGrants: 1, getAssets: 1, getDiagnosticGrantAudit: 1 },
  'components/events/DiagnosticJobHistoryPanel.tsx': { getDiagnosticJobs: 1, getAlertAnalyses: 1 },
  'components/events/DockerGrantForm.tsx': { getDiagnosticGrants: 1 },
  'components/events/KubernetesGrantForm.tsx': { getDiagnosticGrants: 1 },
  'components/events/MySQLGrantForm.tsx': { getDiagnosticGrants: 1 },
  'components/events/RabbitMQGrantForm.tsx': { getDiagnosticGrants: 1 },
  'components/events/RedisGrantForm.tsx': { getDiagnosticGrants: 1 },
  'components/events/RecoveryVerificationPanel.tsx': { getRecoveryHistory: 1, getRecoveryEvaluations: 1 },
  'components/events/useExternalAlertData.ts': { getExternalAlert: 1, getAlertTimeline: 1, getAlertAnalyses: 1 },
  'components/settings/StorageSettingsPanel.tsx': { getCleanupPreview: 1 },
};

const loaders = new Set([
  'useResource/useResource', 'resourceStore/fetchResource', 'resourceStore/prefetchResource',
  'useMonitoringRequest/useMonitoringRequest', 'useCheckHistory/useCheckHistory',
  'useSettingsDraft/useSettingsDraft',
]);
const readName = /^(?:get|list|fetch|read|load|query|search)(?:[A-Z_]|$)/;

function isWrite(call, name) {
  if (!ts.isCallExpression(call) || !['fetch', 'apiFetch', 'validatedFetch', 'eventRequest'].includes(name)) return false;
  const options = call.arguments[1];
  if (name === 'eventRequest') return /^(POST|PUT|PATCH|DELETE)$/i.test(call.arguments[2]?.text ?? '');
  if (!options || !ts.isObjectLiteralExpression(options)) return false;
  const method = options.properties.find(prop => prop.name?.text === 'method');
  return /^(POST|PUT|PATCH|DELETE)$/i.test(method?.initializer?.text ?? '');
}

export function checkPageReads(file, text) {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
  // Bind names locally so aliases work and shadowed imports are not mistaken for reads.
  const options = { noLib: true, noResolve: true, types: [], allowJs: true };
  const host = ts.createCompilerHost(options);
  host.getSourceFile = () => source;
  const checker = ts.createProgram([file], options, host).getTypeChecker();
  const symbol = node => checker.getSymbolAtLocation(node);
  const imports = new Map();
  const refs = new Map();
  const reads = [];
  const remaining = { ...exceptions[file] };
  for (const statement of source.statements) {
    if (!ts.isImportDeclaration(statement) || statement.importClause?.isTypeOnly) continue;
    const path = statement.moduleSpecifier.text;
    const bindings = statement.importClause?.namedBindings;
    if (!bindings) continue;
    if (ts.isNamespaceImport(bindings)) imports.set(symbol(bindings.name), { path });
    else for (const spec of bindings.elements) {
      if (!spec.isTypeOnly) imports.set(symbol(spec.name), { path, name: (spec.propertyName ?? spec.name).text });
    }
  }
  function imported(node) {
    if (ts.isIdentifier(node)) return imports.get(symbol(node));
    if (ts.isPropertyAccessExpression(node)) {
      const binding = imports.get(symbol(node.expression));
      if (binding && !binding.name) return { path: binding.path, name: node.name.text };
    }
  }
  function visit(node) {
    if (ts.isImportDeclaration(node) || ts.isTypeNode(node)) return;
    if (ts.isIdentifier(node) && node.parent.name !== node) {
      const key = symbol(node);
      if (key) {
        if (!refs.has(key)) refs.set(key, []);
        refs.get(key).push(node);
      }
    }
    if ((ts.isIdentifier(node) && node.parent.name !== node) || ts.isPropertyAccessExpression(node)) {
      const binding = imported(node);
      const native = ts.isIdentifier(node) ? node.text === 'fetch' && !symbol(node)
        : node.name.text === 'fetch' && ['window', 'globalThis'].includes(node.expression.getText(source));
      const name = native ? 'fetch' : binding?.name;
      if (name && (native || /(^|\/)api(\/|$)/.test(binding?.path ?? ''))
        && (readName.test(name) || ['apiFetch', 'validatedFetch', 'eventRequest'].includes(name))
        && !isWrite(node.parent, name)) reads.push({ node, name });
    }
    ts.forEachChild(node, visit);
  }
  visit(source);

  function isLoader(node) {
    while (ts.isConditionalExpression(node.parent) && node.parent.condition !== node) node = node.parent;
    const call = node.parent;
    if (!ts.isCallExpression(call) || call.arguments[1] !== node) return false;
    const binding = imported(call.expression);
    return binding && loaders.has(`${binding.path.split('/').at(-1)}/${binding.name}`);
  }
  function managed(node) {
    if (isLoader(node)) return true;
    for (let scope = node.parent; scope; scope = scope.parent) {
      if (!ts.isFunctionLike(scope)) continue;
      if (isLoader(scope)) return true;
      let owner = scope;
      if (ts.isCallExpression(scope.parent) && imported(scope.parent.expression)?.name === 'useCallback') {
        owner = scope.parent;
      }
      const id = ts.isFunctionDeclaration(owner) ? owner.name
        : ts.isVariableDeclaration(owner.parent) ? owner.parent.name : undefined;
      const uses = id && refs.get(symbol(id));
      if (uses?.length && uses.every(isLoader)) return true;
    }
    return false;
  }
  const findings = [];
  for (const { node, name } of reads) {
    if (managed(node)) continue;
    if (remaining[name] > 0) {
      remaining[name]--;
      continue;
    }
    const { line, character } = source.getLineAndCharacterOfPosition(node.getStart(source));
    findings.push(`src/${file}:${line + 1}:${character + 1} ${name} 绕过统一读取，请使用 useResource 或封装它的 hook`);
  }
  return findings;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const root = fileURLToPath(new URL('../src/', import.meta.url));
  const findings = [];
  for (const dir of ['pages', 'hooks', 'components']) {
    for (const path of readdirSync(resolve(root, dir), { recursive: true })) {
      if (!/\.[jt]sx?$/.test(path) || /\.(?:test|spec|d)[.-]/.test(path)) continue;
      const file = `${dir}/${path.replaceAll('\\', '/')}`;
      findings.push(...checkPageReads(file, readFileSync(resolve(root, file), 'utf8')));
    }
  }
  if (findings.length) {
    console.error(findings.join('\n'));
    process.exitCode = 1;
  } else console.log('页面、组件与 hooks 的统一读取检查通过');
}
