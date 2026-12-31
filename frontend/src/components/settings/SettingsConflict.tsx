import { Alert, Button } from 'antd';
import { RotateCcw } from 'lucide-react';

export function SettingsConflict({ onDiscard, disabled }: { onDiscard: () => void; disabled: boolean }) {
  return <Alert showIcon type="warning" message="此配置已在其他位置更新，当前草稿已保留。"
    action={<Button icon={<RotateCcw size={15} />} disabled={disabled} onClick={onDiscard}>放弃草稿并载入</Button>} />;
}
