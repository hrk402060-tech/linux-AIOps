import React from 'react';
import ReactDOM from 'react-dom/client';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';

import App from './App';
import './styles.css';
import './ai-agent.css';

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
          colorBgLayout: color('canvas'),
          colorTextHeading: color('heading'),
          colorTextSecondary: color('secondary'),
          borderRadius: 6,
          fontFamily: "Inter, 'Noto Sans SC', 'Microsoft YaHei', sans-serif",
        },
        components: {
          Button: { controlHeight: 36 },
          Menu: {
            itemColor: color('text'),
            itemHoverColor: color('primary'),
            itemHoverBg: color('hover'),
            itemSelectedColor: color('primary'),
            itemSelectedBg: color('selected'),
          },
          Table: { headerBg: color('canvas'), headerColor: color('text'), rowHoverBg: color('hover') },
        },
      }}
    >
      <App />
    </ConfigProvider>
  </React.StrictMode>,
);
