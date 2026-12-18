export const noMemory = () => Object.create(null);
export const notebook = () => Object.create(null);
export const reflectionLog = () => [];


notebook.remember = (state, key, value) => {
  if (!key.trim() || value.length > 2400) throw new Error('Use a nonempty key and at most 2400 characters');
  state.notes[key] = value;
  return { saved: key };
};
reflectionLog.append = (state, note) => state.notes.push(note);
