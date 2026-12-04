import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "FactGate External",
  description: "반출 묶음의 합성 주장을 외부 근거로 확인하고 팩트 팩 묶음을 만듭니다",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ko">
      <body>{children}</body>
    </html>
  );
}
