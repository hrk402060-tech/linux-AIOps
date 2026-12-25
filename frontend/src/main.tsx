import React from 'react';
import ReactDOM from 'react-dom/client';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';

import App from './App';
import './styles.css';
import './ai-agent.css';
import './redesign.css';

// Ant Design needs resolved colors to generate its interaction palettes.
const styles = getComputedStyle(document.documentElement);
const color = (name: string): string => styles.getPropertyValue(`--ops-${name}`).trim();

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: color('primary'),
          colorInfo: color('primary'),
          colorLink: color('primary'),
          colorPrimaryBg: color('selected'),
          colorBorder: color('border'),
          colorBorderSecondary: '#edf3ef',
          colorBgLayout: color('canvas'),
          colorBgContainer: color('surface'),
          colorTextHeading: color('heading'),
          colorText: color('text'),
          colorTextSecondary: color('secondary'),
          borderRadius: 10,
          borderRadiusLG: 16,
          borderRadiusSM: 8,
          controlHeight: 38,
          fontSize: 14,
          boxShadowSecondary: '0 2px 4px rgba(15, 43, 31, 0.04), 0 26px 48px -28px rgba(15, 43, 31, 0.36)',
          fontFamily: "Inter, 'Noto Sans SC', 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', sans-serif",
        },
        components: {
          Button: {
            controlHeight: 38,
            fontWeight: 500,
            primaryShadow: '0 10px 22px -14px rgba(14, 122, 90, 0.65)',
            defaultShadow: 'none',
            dangerShadow: '0 10px 22px -14px rgba(190, 55, 45, 0.5)',
          },
          Menu: {
            itemColor: color('text'),
            itemHoverColor: color('primary'),
            itemHoverBg: color('hover'),
            itemSelectedColor: color('primary'),
            itemSelectedBg: color('selected'),
          },
          Table: {
            headerBg: '#f7faf8',
            headerColor: '#62786d',
            headerSplitColor: 'transparent',
            headerBorderRadius: 0,
            rowHoverBg: '#f7fbf9',
            borderColor: '#edf3ef',
            cellPaddingBlock: 14,
            cellPaddingInline: 16,
            cellFontSize: 13,
          },
          Tabs: {
            inkBarColor: color('primary'),
            itemColor: '#667c71',
            itemHoverColor: color('primary'),
            itemSelectedColor: color('primary'),
          },
        },
      }}
    >
      <App />
    </ConfigProvider>
  </React.StrictMode>,
);
