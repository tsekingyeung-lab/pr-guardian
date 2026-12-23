import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "PR Guardian",
  description: "Stateful Multi-Agent PR Review & Verified Patch System",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-slate-950 text-slate-100 antialiased">
        {children}
      </body>
    </html>
  );
}
