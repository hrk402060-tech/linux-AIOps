import { createRoot } from 'react-dom/client';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { Management } from './Management';
import './management.css';

createRoot(document.getElementById('root')!).render(
  <ConfigProvider locale={zhCN} button={{ autoInsertSpace: false }}
    theme={{ token: { colorPrimary: '#235ed8', colorText: '#263952', colorBorder: '#d9e0eb',
      borderRadius: 6, controlHeight: 36, fontFamily: 'inherit' },
    components: { Table: { headerBg: '#f4f7fa', headerSplitColor: 'transparent', cellPaddingBlock: 12 } } }}>
    <Management />
  </ConfigProvider>,
);
