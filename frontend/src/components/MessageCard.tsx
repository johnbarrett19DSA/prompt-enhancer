import React, { useState, useRef, useEffect } from 'react';
import {
  Copy,
  Check,
  ChevronDown,
  ChevronUp,
  Brain,
  Sparkles,
  User,
  ZoomIn,
  MoreHorizontal,
  RotateCcw,
  GitBranch,
  Trash2,
} from 'lucide-react';
import { Message } from '../types';
import { getAssetUrl } from '../api';

interface MessageCardProps {
  message: Message;
  isStreaming?: boolean;
  isCatchingUp?: boolean;
  onImageClick?: (imageUrl: string) => void;
  onRewind?: (message: Message) => void;
  onBranch?: (message: Message) => void;
  onDelete?: (message: Message) => void;
}

export function cleanPromptText(raw: string): string {
  if (!raw) return '';
  let text = raw.trim();
  // Closed think/thought/thinking tags
  text = text.replace(/<\s*(?:think|thought|thinking)(?:\s+[^>]*)?>[\s\S]*?<\s*\/\s*(?:think|thought|thinking)\s*>/gi, '').trim();
  // Orphaned closing tag at start
  text = text.replace(/^[\s\S]*?<\s*\/\s*(?:think|thought|thinking)\s*>/i, '').trim();
  // Orphaned opening tag at end
  text = text.replace(/<\s*(?:think|thought|thinking)(?:\s+[^>]*)?>[\s\S]*$/i, '').trim();
  // Details tag
  text = text.replace(/<\s*details(?:\s+[^>]*)?>[\s\S]*?<\s*\/\s*details\s*>/gi, '').trim();
  // Markdown code block full match
  const codeblockMatch = text.match(/^```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n```$/);
  if (codeblockMatch) {
    text = codeblockMatch[1].trim();
  } else if (text.startsWith('```') && text.endsWith('```')) {
    const lines = text.split('\n');
    if (lines.length >= 2) {
      text = lines.slice(1, -1).join('\n').trim();
    }
  } else {
    const embeddedMatch = text.match(/```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n```/);
    if (embeddedMatch && (text.toLowerCase().startsWith('here is') || text.toLowerCase().startsWith('prompt:'))) {
      text = embeddedMatch[1].trim();
    }
  }
  // Re-run closed tags in case inside code fence
  text = text.replace(/<\s*(?:think|thought|thinking)(?:\s+[^>]*)?>[\s\S]*?<\s*\/\s*(?:think|thought|thinking)\s*>/gi, '').trim();
  return text;
}

export function extractInlineThinking(raw: string): string {
  if (!raw) return '';
  const thoughts: string[] = [];
  const tagRegex = /<\s*(?:think|thought|thinking)(?:\s+[^>]*)?>([\s\S]*?)<\s*\/\s*(?:think|thought|thinking)\s*>/gi;
  let remaining = raw.replace(tagRegex, (_match, th) => {
    if (th && th.trim()) thoughts.push(th.trim());
    return '';
  });

  const orphanedClose = remaining.match(/^([\s\S]*?)<\s*\/\s*(?:think|thought|thinking)\s*>/i);
  if (orphanedClose && orphanedClose[1].trim()) {
    thoughts.push(orphanedClose[1].trim());
    remaining = remaining.slice(orphanedClose[0].length);
  }

  const orphanedOpen = remaining.match(/<\s*(?:think|thought|thinking)(?:\s+[^>]*)?>([\s\S]*)$/i);
  if (orphanedOpen && orphanedOpen[1].trim()) {
    thoughts.push(orphanedOpen[1].trim());
  }

  return thoughts.join('\n\n');
}

export async function copyToClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (err) {
    console.warn('navigator.clipboard.writeText failed, trying execCommand fallback:', err);
  }

  try {
    const textArea = document.createElement('textarea');
    textArea.value = text;
    textArea.style.position = 'fixed';
    textArea.style.left = '-9999px';
    textArea.style.top = '-9999px';
    textArea.setAttribute('readonly', '');
    document.body.appendChild(textArea);
    textArea.focus();
    textArea.select();
    const successful = document.execCommand('copy');
    document.body.removeChild(textArea);
    return successful;
  } catch (fallbackErr) {
    console.error('execCommand copy fallback failed:', fallbackErr);
    return false;
  }
}

export const MessageCard: React.FC<MessageCardProps> = ({
  message,
  isStreaming = false,
  isCatchingUp = false,
  onImageClick,
  onRewind,
  onBranch,
  onDelete,
}) => {
  const [copied, setCopied] = useState(false);
  const [userCopied, setUserCopied] = useState(false);
  const [showThinking, setShowThinking] = useState(false);
  const [isMenuOpen, setIsMenuOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [menuDirection, setMenuDirection] = useState<'down' | 'up'>('down');
  const menuRef = useRef<HTMLDivElement>(null);
  const userButtonRef = useRef<HTMLButtonElement>(null);
  const assistantButtonRef = useRef<HTMLButtonElement>(null);

  const toggleMenu = (btnRef: React.RefObject<HTMLButtonElement>) => {
    if (!isMenuOpen && btnRef.current) {
      const rect = btnRef.current.getBoundingClientRect();
      const windowHeight = window.innerHeight || document.documentElement.clientHeight;
      const spaceBelow = windowHeight - rect.bottom;
      const spaceAbove = rect.top;
      if (spaceBelow < 220 && spaceAbove > spaceBelow) {
        setMenuDirection('up');
      } else {
        setMenuDirection('down');
      }
    }
    setIsMenuOpen((prev) => !prev);
    setConfirmDelete(false);
  };

  useEffect(() => {
    if (!isMenuOpen) return;
    const handleClickOutside = (e: MouseEvent | TouchEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setIsMenuOpen(false);
        setConfirmDelete(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setIsMenuOpen(false);
        setConfirmDelete(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('touchstart', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('touchstart', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isMenuOpen]);

  useEffect(() => {
    if (isStreaming || isCatchingUp) {
      setIsMenuOpen(false);
      setConfirmDelete(false);
    }
  }, [isStreaming, isCatchingUp]);

  const isAssistant = message.role === 'assistant';
  const displayContent = isAssistant ? cleanPromptText(message.content || '') : (message.content || '');
  const thinkingContent = (message.thinking && message.thinking.trim()) || (isAssistant ? extractInlineThinking(message.content || '') : '');

  const handleCopy = async () => {
    const textToCopy = isAssistant ? cleanPromptText(message.content || '') : (message.content || '');
    if (!textToCopy) return;
    const ok = await copyToClipboard(textToCopy);
    if (ok) {
      if (typeof navigator !== 'undefined' && navigator.vibrate) {
        try {
          navigator.vibrate([20]);
        } catch {}
      }
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  const handleCopyUser = async () => {
    if (!message.content) return;
    const ok = await copyToClipboard(message.content);
    if (ok) {
      if (typeof navigator !== 'undefined' && navigator.vibrate) {
        try {
          navigator.vibrate([15]);
        } catch {}
      }
      setUserCopied(true);
      setTimeout(() => setUserCopied(false), 2000);
    }
  };

  const renderActionMenu = (isUserMsg: boolean) => {
    const btnRef = isUserMsg ? userButtonRef : assistantButtonRef;
    return (
      <div className="relative" ref={menuRef}>
        <button
          ref={btnRef}
          type="button"
          onClick={() => toggleMenu(btnRef)}
          disabled={isStreaming || isCatchingUp}
          className={
            isUserMsg
              ? "w-7 h-7 rounded-lg text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800/80 transition-colors flex items-center justify-center touch-manipulation disabled:opacity-30 disabled:pointer-events-none active:scale-95"
              : "w-7 h-7 sm:w-8 sm:h-8 rounded-xl bg-zinc-900 hover:bg-zinc-800 text-zinc-400 hover:text-zinc-100 border border-zinc-700/80 transition-colors flex items-center justify-center touch-manipulation disabled:opacity-30 disabled:pointer-events-none active:scale-95"
          }
          title="More actions"
          aria-label="Message context actions"
        >
          <MoreHorizontal className="w-3.5 h-3.5" />
        </button>

        {isMenuOpen && (
          <div
            className={`absolute right-0 ${
              menuDirection === 'up' ? 'bottom-full mb-1.5' : 'top-full mt-1.5'
            } w-60 max-w-[calc(100vw-2rem)] rounded-xl bg-zinc-900/95 backdrop-blur-md border border-zinc-700/80 shadow-2xl z-50 animate-in fade-in zoom-in-95 duration-100 overflow-hidden text-zinc-200`}
          >
          {confirmDelete ? (
            <div className="p-3 space-y-2.5">
              <div className="text-xs text-zinc-200 font-medium leading-snug">
                Delete this message permanently?
              </div>
              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setConfirmDelete(false)}
                  className="px-2.5 py-1 text-xs rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300 font-medium transition-colors"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setIsMenuOpen(false);
                    setConfirmDelete(false);
                    onDelete?.(message);
                  }}
                  className="px-2.5 py-1 text-xs rounded-lg bg-red-600 hover:bg-red-500 text-white font-semibold transition-colors"
                >
                  Delete
                </button>
              </div>
            </div>
          ) : (
            <div className="py-1">
              <button
                type="button"
                onClick={() => {
                  setIsMenuOpen(false);
                  onRewind?.(message);
                }}
                className="w-full flex items-start gap-2.5 px-3 py-2 text-left hover:bg-zinc-800/80 transition-colors group"
              >
                <RotateCcw className="w-4 h-4 text-zinc-400 group-hover:text-zinc-200 mt-0.5 shrink-0" />
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-zinc-200">
                    {isUserMsg ? 'Rewind to this prompt' : 'Rewind to here'}
                  </div>
                  <div className="text-[10px] text-zinc-400 leading-tight">
                    {isUserMsg
                      ? 'Deletes later messages and restores prompt into input'
                      : 'Deletes subsequent messages and continues from here'}
                  </div>
                </div>
              </button>

              <button
                type="button"
                onClick={() => {
                  setIsMenuOpen(false);
                  onBranch?.(message);
                }}
                className="w-full flex items-start gap-2.5 px-3 py-2 text-left hover:bg-zinc-800/80 transition-colors group"
              >
                <GitBranch className="w-4 h-4 text-zinc-400 group-hover:text-zinc-200 mt-0.5 shrink-0" />
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-zinc-200">
                    Branch to new chat
                  </div>
                  <div className="text-[10px] text-zinc-400 leading-tight">
                    Fork history up to this message into a new chat
                  </div>
                </div>
              </button>

              <div className="my-1 border-t border-zinc-800" />

              <button
                type="button"
                onClick={() => setConfirmDelete(true)}
                className="w-full flex items-center gap-2.5 px-3 py-2 text-left text-red-400 hover:text-red-300 hover:bg-red-950/40 transition-colors group"
              >
                <Trash2 className="w-4 h-4 text-red-400 shrink-0" />
                <span className="text-xs font-semibold">Delete message</span>
              </button>
            </div>
          )}
        </div>
      )}
    </div>
    );
  };

  const wordCount = displayContent ? displayContent.trim().split(/\s+/).filter(Boolean).length : 0;
  const charCount = displayContent ? displayContent.length : 0;

  if (!isAssistant) {
    // User message card with 1-tap copy button and image attachment preview
    return (
      <div className={`flex justify-end mb-4 animate-in fade-in duration-150 ${isMenuOpen ? 'relative z-40' : 'relative z-10'}`}>
        <div className="max-w-[88%] sm:max-w-[80%] rounded-2xl bg-zinc-900 border border-zinc-800/80 px-4 py-3 text-zinc-100 shadow-sm">
          <div className="flex items-center justify-between gap-3 mb-2 text-[10px] uppercase font-semibold tracking-wider text-zinc-500">
            <div className="flex items-center gap-1.5">
              <User className="w-3 h-3 text-zinc-500" />
              <span>Iteration Request</span>
              {message.target_words && (
                <span className="px-1.5 py-0.2 rounded bg-zinc-800 text-zinc-400 font-mono lowercase">
                  ~{message.target_words}w
                </span>
              )}
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={handleCopyUser}
                className={`flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-medium tracking-normal transition-all active:scale-95 touch-manipulation ${
                  userCopied
                    ? 'bg-zinc-800 text-zinc-200'
                    : 'text-zinc-500 hover:text-zinc-300 hover:bg-zinc-800/60'
                }`}
                aria-label="Copy input to clipboard"
              >
                {userCopied ? (
                  <>
                    <Check className="w-3 h-3 stroke-[2.5] text-zinc-300" />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="w-3 h-3 stroke-[1.75]" />
                    <span>Copy</span>
                  </>
                )}
              </button>
              {renderActionMenu(true)}
            </div>
          </div>

          {/* Reference Image Thumbnail */}
          {message.image_url && (
            <div className="mb-2.5">
              <div
                onClick={() => onImageClick?.(message.image_url!)}
                className="relative group inline-block rounded-xl overflow-hidden border border-zinc-700/80 cursor-pointer shadow-md bg-zinc-950"
              >
                <img
                  src={getAssetUrl(message.image_url)}
                  alt="Reference input"
                  className="w-28 h-28 sm:w-36 sm:h-36 object-cover transition-transform duration-200 group-hover:scale-105"
                  onError={(e) => {
                    const img = e.currentTarget;
                    if (!img.src.includes('/promptforge') && img.src.includes('/api/uploads/')) {
                      img.src = img.src.replace('/api/uploads/', '/promptforge/api/uploads/');
                    }
                  }}
                />
                <div className="absolute inset-0 bg-black/40 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center gap-1 text-[11px] font-medium text-white">
                  <ZoomIn className="w-3.5 h-3.5" />
                  <span>View</span>
                </div>
              </div>
            </div>
          )}

          {message.content && (
            <div className="text-sm leading-relaxed whitespace-pre-wrap select-text text-zinc-200">
              {message.content}
            </div>
          )}
        </div>
      </div>
    );
  }

  // Assistant prompt architect card
  const targetWords = message.target_words;
  const isWithinBudget = targetWords ? Math.abs(wordCount - targetWords) / targetWords <= 0.15 : false;

  return (
    <div className={`mb-5 animate-in fade-in slide-in-from-bottom-1 duration-200 ${isMenuOpen ? 'relative z-40' : 'relative z-10'}`}>
      <div className="rounded-2xl bg-zinc-950 border border-zinc-800 shadow-xl transition-all relative">
        {/* Dedicated Top Action Bar */}
        <div className="flex items-center justify-between px-3.5 py-2.5 bg-black/60 border-b border-zinc-800/80 flex-wrap gap-2 rounded-t-2xl">
          <div className="flex items-center gap-2 flex-wrap">
            <div className="flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-zinc-900 border border-zinc-800 text-zinc-300">
              <Sparkles className="w-3 h-3 text-zinc-400 stroke-[2]" />
              <span className="text-[10px] font-semibold tracking-wider uppercase">
                Generated Prompt
              </span>
            </div>

            {charCount > 0 && (
              <div className="flex items-center gap-1.5 text-[10px] font-mono text-zinc-500">
                <span>{wordCount} words</span>
                {targetWords && (
                  <span
                    className={`px-1.5 py-0.2 rounded text-[10px] font-medium ${
                      isWithinBudget
                        ? 'bg-emerald-950/60 text-emerald-400 border border-emerald-900/60'
                        : 'bg-zinc-900 text-zinc-400 border border-zinc-800'
                    }`}
                  >
                    Target: {targetWords}w
                  </span>
                )}
                <span>· {charCount} chars</span>
              </div>
            )}
          </div>

          <div className="flex items-center gap-1.5">
            {/* 1-Tap Prompt Copy Button */}
            <button
              type="button"
              onClick={handleCopy}
              disabled={!displayContent}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold tracking-tight transition-all active:scale-95 ${
                copied
                  ? 'bg-zinc-100 text-black border border-white'
                  : 'bg-zinc-900 hover:bg-zinc-800 text-zinc-200 border border-zinc-700/80'
              }`}
              aria-label="Copy prompt to clipboard"
            >
              {copied ? (
                <>
                  <Check className="w-3.5 h-3.5 stroke-[2.5]" />
                  <span>Copied</span>
                </>
              ) : (
                <>
                  <Copy className="w-3.5 h-3.5 stroke-[1.75]" />
                  <span>Copy Prompt</span>
                </>
              )}
            </button>
            {renderActionMenu(false)}
          </div>
        </div>

        {/* Optional Collapsible Reasoning Drawer */}
        {thinkingContent ? (
          <div className="border-b border-zinc-900 bg-black/40">
            <button
              type="button"
              onClick={() => setShowThinking(!showThinking)}
              className="w-full flex items-center justify-between px-3.5 py-1.5 text-[11px] text-zinc-500 hover:text-zinc-300 transition-colors"
            >
              <div className="flex items-center gap-1.5">
                <Brain className="w-3 h-3 text-zinc-500" />
                <span className="font-mono">Extended Thought Trace</span>
              </div>
              {showThinking ? (
                <ChevronUp className="w-3.5 h-3.5" />
              ) : (
                <ChevronDown className="w-3.5 h-3.5" />
              )}
            </button>
            {showThinking && (
              <div className="px-4 py-2.5 text-xs text-zinc-400 font-mono leading-relaxed bg-black/70 border-t border-zinc-900 whitespace-pre-wrap max-h-48 overflow-y-auto select-text">
                {thinkingContent}
              </div>
            )}
          </div>
        ) : null}

        {/* Pure Prompt Content Display */}
        <div className="p-4 sm:p-5 select-text">
          {displayContent ? (
            <>
              <p className="text-sm sm:text-base leading-relaxed text-zinc-100 whitespace-pre-wrap font-normal selection:bg-zinc-800 selection:text-white">
                {displayContent}
              </p>
              {isCatchingUp && (
                <div className="mt-3 pt-2.5 border-t border-zinc-900/80 flex items-center gap-2 text-zinc-400 text-xs font-mono">
                  <span className="w-2 h-2 rounded-full bg-zinc-400 animate-ping" />
                  <span>Completing generation on server...</span>
                </div>
              )}
            </>
          ) : isCatchingUp ? (
            <div className="flex items-center gap-2 py-2 text-zinc-400 text-xs font-mono">
              <span className="w-2 h-2 rounded-full bg-zinc-400 animate-ping" />
              <span>Completing generation on server...</span>
            </div>
          ) : isStreaming ? (
            <div className="flex items-center gap-2 py-2 text-zinc-500 text-xs font-mono">
              <span className="w-2 h-2 rounded-full bg-zinc-400 animate-ping" />
              <span>Synthesizing optimal image prompt...</span>
            </div>
          ) : (
            <div className="text-zinc-600 text-xs italic">Empty prompt</div>
          )}
        </div>

        {/* Dedicated Bottom Copy Action for long prompts */}
        {charCount > 300 && (
          <div className="flex items-center justify-between px-3.5 py-2 bg-black/40 border-t border-zinc-900 rounded-b-2xl">
            <span className="text-[10px] text-zinc-600 font-mono">Ready for Image Generator</span>
            <button
              type="button"
              onClick={handleCopy}
              className={`flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium transition-all active:scale-95 ${
                copied
                  ? 'bg-zinc-100 text-black'
                  : 'text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900'
              }`}
            >
              {copied ? (
                <>
                  <Check className="w-3 h-3 stroke-[2.5]" />
                  <span>Copied</span>
                </>
              ) : (
                <>
                  <Copy className="w-3 h-3 stroke-[1.75]" />
                  <span>Copy Prompt</span>
                </>
              )}
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
