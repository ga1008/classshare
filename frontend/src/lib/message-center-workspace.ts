export const MESSAGE_CENTER_WORKSPACE_EVENT = 'lanshare:message-center-workspace-change';
export const MESSAGE_CENTER_WORKSPACE_COMMAND_EVENT = 'lanshare:message-center-workspace-command';

export type MessageCenterWorkspaceMode = 'full' | 'notifications' | 'private';

export type MessageCenterWorkspaceSnapshot = {
  lqEnabled: boolean;
  actionBusy: boolean;
  privateHref: string;
  notificationsHref: string;
  loadStatus: 'idle' | 'loading' | 'ready' | 'error';
  loadError: string;
  mode: MessageCenterWorkspaceMode;
  currentTab: string;
  currentTabLabel: string;
  filterKey: string;
  filterLabel: string;
  keyword: string;
  unreadTotal: number;
  allUnreadTotal: number;
  notificationUnreadTotal: number;
  privateUnreadTotal: number;
  currentTabUnread: number;
  itemTotal: number;
  totalItemsCount: number;
  page: number;
  pageSize: number;
  totalPages: number;
  unreadItemTotal: number;
  contactTotal: number;
  visibleContactTotal: number;
  blockCount: number;
  privateOpen: boolean;
  hasConversation: boolean;
  currentContactName: string;
  currentContactSubtitle: string;
  currentContactUnread: number;
  canSend: boolean;
  isBlocked: boolean;
  aiPending: boolean;
  pendingAttachmentCount: number;
  filteredMessageTotal: number;
  isSendingMessage: boolean;
  sendCooldownSeconds: number;
};

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
}

function toNumber(value: unknown, fallback = 0): number {
  const numberValue = Number(value);
  return Number.isFinite(numberValue) ? Math.max(0, numberValue) : fallback;
}

function toBoolean(value: unknown): boolean {
  return value === true || value === 1 || value === '1' || value === 'true';
}

function toText(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback;
}

function normalizeMode(value: unknown): MessageCenterWorkspaceMode {
  return value === 'notifications' || value === 'private' || value === 'full'
    ? value
    : 'full';
}

export function normalizeMessageCenterWorkspaceSnapshot(value: unknown): MessageCenterWorkspaceSnapshot {
  const record = asRecord(value);
  const currentTab = toText(record.currentTab, 'all');
  const privateOpen = toBoolean(record.privateOpen);
  const unreadTotal = toNumber(record.unreadTotal);
  const hasSplit = record.notificationUnreadTotal != null || record.privateUnreadTotal != null || record.allUnreadTotal != null;
  const notificationUnreadTotal = hasSplit
    ? toNumber(record.notificationUnreadTotal)
    : (privateOpen ? 0 : unreadTotal);
  const privateUnreadTotal = hasSplit
    ? toNumber(record.privateUnreadTotal)
    : (privateOpen ? unreadTotal : 0);
  const allUnreadTotal = record.allUnreadTotal != null
    ? toNumber(record.allUnreadTotal)
    : (hasSplit ? notificationUnreadTotal + privateUnreadTotal : unreadTotal);
  const itemTotal = toNumber(record.itemTotal);
  const totalItemsCount = record.totalItemsCount != null ? toNumber(record.totalItemsCount) : itemTotal;

  return {
    lqEnabled: toBoolean(record.lqEnabled),
    actionBusy: toBoolean(record.actionBusy),
    privateHref: toText(record.privateHref, '/profile?section=private&tab=private_message#profile-message-center'),
    notificationsHref: toText(record.notificationsHref, '/profile?section=notifications#profile-message-center'),
    loadStatus: record.loadStatus === 'loading' || record.loadStatus === 'error' || record.loadStatus === 'idle'
      ? record.loadStatus : 'ready',
    loadError: toText(record.loadError),
    mode: normalizeMode(record.mode),
    currentTab,
    currentTabLabel: toText(record.currentTabLabel, currentTab === 'private_message' ? '私信' : '全部'),
    filterKey: toText(record.filterKey, 'all'),
    filterLabel: toText(record.filterLabel, '全部'),
    keyword: toText(record.keyword),
    unreadTotal,
    allUnreadTotal,
    notificationUnreadTotal,
    privateUnreadTotal,
    currentTabUnread: toNumber(record.currentTabUnread),
    itemTotal,
    totalItemsCount,
    page: Math.max(1, toNumber(record.page, 1)),
    pageSize: Math.max(1, toNumber(record.pageSize, 20)),
    totalPages: toNumber(record.totalPages, 0),
    unreadItemTotal: toNumber(record.unreadItemTotal),
    contactTotal: toNumber(record.contactTotal),
    visibleContactTotal: toNumber(record.visibleContactTotal),
    blockCount: toNumber(record.blockCount),
    privateOpen,
    hasConversation: toBoolean(record.hasConversation),
    currentContactName: toText(record.currentContactName),
    currentContactSubtitle: toText(record.currentContactSubtitle),
    currentContactUnread: toNumber(record.currentContactUnread),
    canSend: toBoolean(record.canSend),
    isBlocked: toBoolean(record.isBlocked),
    aiPending: toBoolean(record.aiPending),
    pendingAttachmentCount: toNumber(record.pendingAttachmentCount),
    filteredMessageTotal: toNumber(record.filteredMessageTotal),
    isSendingMessage: toBoolean(record.isSendingMessage),
    sendCooldownSeconds: toNumber(record.sendCooldownSeconds),
  };
}

export function buildMessageCenterWorkspaceMessage(snapshot: MessageCenterWorkspaceSnapshot): string {
  if (snapshot.loadStatus === 'loading') return '正在加载，请稍候。';
  if (snapshot.loadStatus === 'error') return snapshot.loadError || '暂时无法加载，请重试。';
  if (snapshot.privateOpen) {
    if (!snapshot.hasConversation) {
      if (snapshot.privateUnreadTotal > 0) {
        return `当前有 ${snapshot.privateUnreadTotal} 条未读私信，请从左侧选择联系人查看。`;
      }
      return snapshot.visibleContactTotal > 0
        ? '选择联系人后即可查看历史私信并继续沟通。'
        : '当前筛选下没有可见联系人，可以调整搜索或切换到通知视图。';
    }
    if (snapshot.aiPending) {
      return 'AI 助教正在回复，完成后会自动同步到当前会话。';
    }
    if (!snapshot.canSend) {
      return snapshot.isBlocked ? '该联系人已在黑名单中，解除后才能继续发送。' : '当前会话只可查看，暂不能发送新消息。';
    }
    return snapshot.currentContactName
      ? `正在和 ${snapshot.currentContactName} 沟通，可继续发送文字或附件。`
      : '当前私信会话已打开，可以继续发送消息。';
  }

  if (snapshot.notificationUnreadTotal > 0 && snapshot.privateUnreadTotal > 0) {
    return `还有 ${snapshot.notificationUnreadTotal} 条未读通知、${snapshot.privateUnreadTotal} 条未读私信（当前分类未读 ${snapshot.currentTabUnread} 条）。`;
  }
  if (snapshot.notificationUnreadTotal > 0) {
    return `还有 ${snapshot.notificationUnreadTotal} 条未读通知，当前分类包含 ${snapshot.currentTabUnread} 条未读。`;
  }
  if (snapshot.privateUnreadTotal > 0) {
    return `通知已全部已读，当前还有 ${snapshot.privateUnreadTotal} 条未读私信待查看。`;
  }
  if (snapshot.keyword) {
    return '搜索结果已按关键词收窄，可以清空关键词回到完整列表。';
  }
  return '所有通知与私信均已查看。';
}

export function getPrimaryMessageCenterMetric(snapshot: MessageCenterWorkspaceSnapshot): {
  label: string;
  value: number;
} {
  if (snapshot.privateOpen) {
    return {
      label: snapshot.hasConversation ? '当前会话消息' : '可见联系人',
      value: snapshot.hasConversation ? snapshot.filteredMessageTotal : snapshot.visibleContactTotal,
    };
  }
  return {
    label: '当前列表',
    value: snapshot.totalItemsCount,
  };
}

export function canUsePrivateWorkspace(snapshot: MessageCenterWorkspaceSnapshot): boolean {
  return snapshot.mode !== 'notifications';
}
