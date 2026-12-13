import { Link } from "@tanstack/react-router";

type CrumbTo =
  | "/"
  | "/channel/$channelGuid"
  | "/channel/$channelGuid/series/$seriesGuid";

export type BreadcrumbItem = {
  label: string;
  to?: CrumbTo;
  params?: Record<string, string>;
};

type BreadcrumbsProps = {
  items: BreadcrumbItem[];
};

export default function Breadcrumbs({ items }: BreadcrumbsProps) {
  return (
    <nav className="breadcrumbs" aria-label="Breadcrumb">
      <ol className="breadcrumbs-list">
        {items.map((item, index) => {
          const isLast = index === items.length - 1;
          return (
            <li key={`${item.label}-${index}`} className="breadcrumbs-item">
              {!isLast && item.to ? (
                <Link to={item.to} params={item.params}>
                  {item.label}
                </Link>
              ) : (
                <span aria-current={isLast ? "page" : undefined}>
                  {item.label}
                </span>
              )}
              {!isLast && (
                <span className="breadcrumbs-separator" aria-hidden="true">
                  /
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
