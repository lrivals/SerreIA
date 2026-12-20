import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { DND_ESPECE } from "@/components/PlanSerre";
import { Palette } from "./Palette";

function PaletteEtat({ especes }: { especes: string[] }) {
  const [autre, setAutre] = useState("");
  return <Palette especes={especes} autre={autre} onAutre={setAutre} />;
}

describe("Palette", () => {
  it("one draggable entry per species, carrying the species", () => {
    render(<PaletteEtat especes={["basilic", "tomate"]} />);
    expect(screen.getByText("Palette")).toBeInTheDocument();
    const tomate = screen.getByTestId("palette-tomate");
    expect(tomate).toHaveAttribute("draggable", "true");
    const setData = vi.fn();
    fireEvent.dragStart(tomate, { dataTransfer: { setData } });
    expect(setData).toHaveBeenCalledWith(DND_ESPECE, "tomate");
  });

  it("another species typed in becomes draggable, in lower case", () => {
    render(<PaletteEtat especes={[]} />);
    expect(screen.queryByText(/fraise/)).not.toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText("autre espèce"), { target: { value: "Fraise" } });
    const fraise = screen.getByText(/fraise/);
    expect(fraise).toHaveAttribute("draggable", "true");
    const setData = vi.fn();
    fireEvent.dragStart(fraise, { dataTransfer: { setData } });
    expect(setData).toHaveBeenCalledWith(DND_ESPECE, "fraise");
  });
});
