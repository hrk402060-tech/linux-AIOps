import { useEffect, useState, type ComponentType } from 'react';
import { Alert, Button, Skeleton } from 'antd';
import { ArrowLeft } from 'lucide-react';

// Cache the code only. Neither props nor API responses belong to the module loader.
export function deferredPage<P extends object>(title: string, load: () => Promise<ComponentType<P>>) {
  let loaded: ComponentType<P> | undefined;
  let pending: Promise<ComponentType<P>> | undefined;
  return function DeferredPage(props: P) {
    const [Page, setPage] = useState(() => loaded);
    const [failure, setFailure] = useState(false);
    useEffect(() => {
      if (Page || failure) return;
      let active = true;
      pending ??= load().then(component => {
        loaded = component;
        return component;
      }).finally(() => { pending = undefined; });
      void pending.then(component => {
        if (active) setPage(() => component);
      }, () => { if (active) setFailure(true); });
      return () => { active = false; };
    }, [Page, failure]);
    if (Page) return <Page {...props} />;
    const back = 'onBack' in props && typeof props.onBack === 'function' ? props.onBack : undefined;
    return <section aria-busy={!failure}>
      <div className="page-heading"><h1>{title}</h1>
        {back && <Button icon={<ArrowLeft size={16} />} onClick={() => back()}>返回工作台</Button>}
      </div>
      {failure ? <Alert type="error" message={`${title}加载失败`}
        action={<Button onClick={() => setFailure(false)}>重试</Button>} /> : <Skeleton active />}
    </section>;
  };
}
