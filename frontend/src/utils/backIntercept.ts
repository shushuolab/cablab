/**
 * backIntercept - 系统返回手势拦截工具。
 *
 * 弹层类组件(选择器、预定弹层、确认对话框等)在打开期间注册拦截器,
 * App.tsx 的 AndroidBackHandler 在执行默认返回逻辑之前先调用
 * `dispatchBackInterceptors()`, 最近注册的拦截器优先响应。
 * 拦截器返回 `true` 表示已消费本次返回(例如关闭了自己),
 * 返回 `false` 则继续尝试更早注册的拦截器。
 *
 * 典型用法(弹层打开期间注册, 关闭/卸载时自动注销):
 *
 *   useEffect(() => {
 *     if (!open) return;
 *     return onBackPress(() => { setOpen(false); return true; });
 *   }, [open]);
 */

type BackInterceptor = () => boolean;

const interceptors: BackInterceptor[] = [];

/** 注册一个返回拦截器, 返回注销函数。后注册的优先响应(栈式)。 */
export function onBackPress(fn: BackInterceptor): () => void {
  interceptors.push(fn);
  return () => {
    const idx = interceptors.indexOf(fn);
    if (idx >= 0) interceptors.splice(idx, 1);
  };
}

/** 从最近注册的拦截器开始逐个尝试; 任一消费则返回 true。 */
export function dispatchBackInterceptors(): boolean {
  for (let i = interceptors.length - 1; i >= 0; i--) {
    const fn = interceptors[i];
    if (fn && fn()) return true;
  }
  return false;
}
