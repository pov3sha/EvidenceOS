import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import { SafeMarkdown } from "./SafeMarkdown";

describe("SafeMarkdown security and citations", () => {
  it("strips raw HTML and blocks remote images to prevent XSS and tracking exfiltration", () => {
    const hostile =
      'Hello <script>alert(1)</script><img src="https://evil.example/pixel.png" onerror="alert(2)" /> ![tracker](https://evil.example/t.gif) [bad](javascript:alert(3))';
    const { container } = render(<SafeMarkdown content={hostile} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
    expect(screen.getByText(/Remote image blocked/i)).toBeInTheDocument();
  });

  it("renders interactive citation chips and triggers callback on click", () => {
    const onCit = vi.fn();
    render(
      <SafeMarkdown
        content="Employees must report incidents within 24 hours [1]."
        citations={[{ id: "cit-1", citation_number: 1, document_title: "Security Policy" }]}
        onCitationClick={onCit}
      />
    );
    const chip = screen.getByRole("button", { name: /Inspect citation 1/i });
    fireEvent.click(chip);
    expect(onCit).toHaveBeenCalledWith(1, "cit-1");
  });
});

